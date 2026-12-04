"""Deterministic GGUF layer planning and fail-closed distributed lifecycle.

No network, shell or phone actions occur here: the trusted adapter provides them.
"""
import hashlib
import ipaddress
import math
import re
import struct
from pathlib import Path

MIB = 1024 * 1024
RESERVE = 600 * MIB
NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\.gguf$')

class PlanError(ValueError):
    pass

def node_budget_bytes(available_bytes, coordinator=False):
    """Planner policy envelope before model, KV-cache, and layer costs."""
    if not isinstance(available_bytes,int) or isinstance(available_bytes,bool) or available_bytes<=0: raise PlanError('unknown_memory')
    return int(available_bytes * (0.6 if coordinator else 0.5))-RESERVE


def _read(f, n):
    b = f.read(n)
    if len(b) != n:
        raise PlanError('truncated_gguf')
    return b


def _unpack(f, fmt):
    return struct.unpack('<' + fmt, _read(f, struct.calcsize(fmt)))[0]


def _string(f):
    n = _unpack(f, 'Q')
    if n > 16 * MIB:
        raise PlanError('oversized_gguf_string')
    return _read(f, n).decode('utf-8', 'strict')


def _value(f, typ, depth=0):
    if depth > 3:
        raise PlanError('nested_gguf_array')
    formats = {0:'B',1:'b',2:'H',3:'h',4:'I',5:'i',6:'f',7:'?',10:'Q',11:'q',12:'d'}
    if typ in formats:
        return _unpack(f, formats[typ])
    if typ == 8:
        return _string(f)
    if typ == 9:
        element, count = _unpack(f, 'I'), _unpack(f, 'Q')
        if count > 10000000:
            raise PlanError('oversized_gguf_array')
        if element in formats:
            f.seek(struct.calcsize(formats[element]) * count, 1)
        else:
            for _ in range(count):
                _value(f, element, depth+1)
        return None
    raise PlanError('unsupported_gguf_type')


def inspect_gguf(path):
    path = Path(path)
    size = path.stat().st_size
    with path.open('rb') as f:
        if _read(f, 4) != b'GGUF': raise PlanError('invalid_gguf')
        version = _unpack(f, 'I')
        if version not in (2,3): raise PlanError('unsupported_gguf_version')
        count, kvcount = _unpack(f, 'Q'), _unpack(f, 'Q')
        if count > 1000000 or kvcount > 1000000: raise PlanError('oversized_gguf_header')
        meta = {}
        for _ in range(kvcount):
            key = _string(f); kind = _unpack(f, 'I'); val = _value(f, kind)
            if val is not None: meta[key] = val
        arch = meta.get('general.architecture')
        layers = meta.get(f'{arch}.block_count')
        emb = meta.get(f'{arch}.embedding_length')
        heads = meta.get(f'{arch}.attention.head_count')
        kvheads = meta.get(f'{arch}.attention.head_count_kv', heads)
        if not isinstance(arch,str) or not all(isinstance(v,int) and not isinstance(v,bool) and v > 0 for v in (layers,emb,heads,kvheads)) or layers > 4096 or emb % heads:
            raise PlanError('missing_model_dimensions')
        keylen = meta.get(f'{arch}.attention.key_length', emb // heads)
        vallen = meta.get(f'{arch}.attention.value_length', emb // heads)
        if not all(isinstance(v,int) and v > 0 for v in (keylen,vallen)): raise PlanError('missing_kv_dimensions')
        tensors = []
        for _ in range(count):
            name = _string(f); dims = _unpack(f,'I')
            if dims > 8: raise PlanError('invalid_tensor_dimensions')
            for _ in range(dims): _unpack(f,'Q')
            _unpack(f,'I'); offset = _unpack(f,'Q'); tensors.append((offset,name))
        align = meta.get('general.alignment', 32)
        if not isinstance(align,int) or align <= 0 or align > MIB: raise PlanError('invalid_alignment')
        data_start = (f.tell() + align - 1) // align * align
        length = size - data_start
        if length < 0: raise PlanError('invalid_tensor_data')
        tensors.sort()
        layer_bytes = [0] * layers; other = 0
        for i, (offset,name) in enumerate(tensors):
            end = tensors[i+1][0] if i+1 < len(tensors) else length
            if offset > end or end > length: raise PlanError('invalid_tensor_offset')
            n = end-offset
            match = re.match(r'^blk\.(\d+)\.', name)
            if match and int(match.group(1)) < layers:
                layer_bytes[int(match.group(1))] += n
            else: other += n
        if not tensors or any(n == 0 for n in layer_bytes): raise PlanError('missing_layer_tensors')
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''): h.update(chunk)
    return {'id':path.name,'size_bytes':size,'sha256':h.hexdigest(),'architecture':arch,
            'layers':layers,'layer_bytes':layer_bytes,'other_bytes':other,'kv_bytes_per_token_layer':kvheads*(keylen+vallen)*2}


def catalog(model_dir):
    """Catalog stable regular GGUF files from a server-owned directory; no URLs."""
    root = Path(model_dir).resolve(); result = []
    for p in sorted(root.iterdir()):
        if not NAME.fullmatch(p.name) or p.is_symlink() or not p.is_file(): continue
        try:
            before = p.stat(); model = inspect_gguf(p); after = p.stat()
            if (before.st_size,before.st_mtime_ns) != (after.st_size,after.st_mtime_ns): continue
            result.append(model)
        except (OSError,ValueError,UnicodeError,OverflowError):
            continue
    return result


def plan(model, coordinator_id, nodes, ctx, layer_counts=None):
    """Plan an explicit list of eligible nodes, coordinator first in execution order.

    Node dicts must be produced by trusted live collection, not client JSON:
    id, available_bytes, eligible(bool), rpc(endpoint for workers). Identity checks
    and fresh health/model verification are repeated in adapter.verify before start.
    """
    if not isinstance(ctx,int) or isinstance(ctx,bool) or not 128 <= ctx <= 131072: raise PlanError('invalid_context')
    if not isinstance(nodes,list) or not nodes or len(nodes)>64: raise PlanError('invalid_nodes')
    ids = [n.get('id') for n in nodes]
    if any(not isinstance(i,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}',i) for i in ids) or len(set(ids))!=len(ids) or coordinator_id not in ids: raise PlanError('invalid_node_ids')
    ordered = [next(n for n in nodes if n['id']==coordinator_id)] + sorted((n for n in nodes if n['id']!=coordinator_id),key=lambda n:n['id'])
    L = model['layers']; layer_bytes = model['layer_bytes']
    if len(ordered)>L or len(layer_bytes)!=L: raise PlanError('too_many_nodes')
    for n in ordered:
        if n.get('eligible') is not True: raise PlanError('node_not_eligible:' + n['id'])
        free = n.get('available_bytes')
        if not isinstance(free,int) or isinstance(free,bool) or free<=0: raise PlanError('unknown_memory:' + n['id'])
    for n in ordered[1:]:
        endpoint = n.get('rpc')
        try:
            if not isinstance(endpoint, str): raise ValueError()
            host, port = endpoint.rsplit(':', 1)
            address = ipaddress.IPv4Address(host)
            if not (address.is_private or address in ipaddress.IPv4Network('100.64.0.0/10')) or address.is_loopback or address.is_link_local or not port.isdecimal() or not 1024 <= int(port) <= 65535: raise ValueError()
        except ValueError:
            raise PlanError('invalid_rpc:' + n['id']) from None
    budgets = [node_budget_bytes(n['available_bytes'], coordinator=i==0) for i,n in enumerate(ordered)]
    costs = [n + ctx*model['kv_bytes_per_token_layer'] for n in layer_bytes]
    # Partition contiguous layers in order with at least one per selected node.
    # Dynamic programming finds a feasible partition without assuming uniform layer size.
    prefix=[0]
    for c in costs: prefix.append(prefix[-1]+c)
    if layer_counts is not None:
        if (not isinstance(layer_counts,dict) or set(layer_counts) != set(ids) or
                any(type(v) is not int or v <= 0 for v in layer_counts.values())):
            raise PlanError('invalid_layer_counts')
        if sum(layer_counts.values()) != L: raise PlanError('layer_count_sum_mismatch')
        parts=[]; start=0
        for i,n in enumerate(ordered):
            end=start+layer_counts[n['id']]
            need=prefix[end]-prefix[start]+(model['other_bytes'] if i==0 else 0)
            if need > budgets[i]: raise PlanError('insufficient_per_node_memory')
            parts.append((start,end,need)); start=end
    else:
        states={0: []}
        for i,n in enumerate(ordered):
            nexts={}; remaining=len(ordered)-i-1
            for start, bounds in states.items():
                for end in range(start+1,L-remaining+1):
                    need=prefix[end]-prefix[start]+(model['other_bytes'] if i==0 else 0)
                    if need <= budgets[i] and end not in nexts:
                        nexts[end]=bounds+[(start,end,need)]
            states=nexts
            if not states: break
        if L not in states: raise PlanError('insufficient_per_node_memory')
        parts=states[L]
    assignments=[]
    for n,(start,end,need),budget in zip(ordered,parts,budgets):
        assignments.append({'device_id':n['id'],'role':'coordinator' if n['id']==coordinator_id else 'worker',
                            'layer_start':start,'layer_end_exclusive':end,'planned_layers':end-start,
                            'estimated_bytes':need,'budget_bytes':budget})
    remote=ordered[1:]; counts=[a['planned_layers'] for a in assignments[1:]]
    native_counts=list(counts)
    if native_counts:
        # llama.cpp counts its output slot among RPC layers even though DistAI
        # pins output tensors on CPU. Charge memory only to transformer blocks.
        native_counts[-1]+=1
    return {'model':model, 'coordinator_device_id':coordinator_id,'context_tokens':ctx,'assignments':assignments,
            'rpc':','.join(n['rpc'] for n in remote),'ngl':sum(counts),'ts':','.join(map(str,native_counts)),
            'estimate':'conservative_android_f16_kv_not_runtime_verified'}


class Controller:
    """Adapter-backed lifecycle: claims remain pinned for any uncertain effect."""
    def __init__(self, adapter): self.adapter=adapter
    def start(self, plan):
        a=self.adapter
        ids=sorted(x['device_id'] for x in plan['assignments'])
        a.claim_all(ids)  # adapter must unwind incomplete acquisition
        mutation_started=False
        try:
            a.verify(plan)
            a.save_state('starting',plan,None)
            mutation_started=True
            a.stop_and_confirm(plan)
            a.start_and_confirm(plan)
            a.save_state('active',plan,None)
            return {'state':'active','plan':plan}
        except Exception as exc:
            if mutation_started:
                # A stop/start timeout is ambiguous. Never retry or release here.
                text=str(exc)
                a.save_state('uncertain',plan,text if re.fullmatch(r'[a-z0-9_]{1,96}',text) else type(exc).__name__)
            else:
                a.release_all()
            raise
    def stop(self):
        a=self.adapter
        # A previous process may have crashed after persisting stopped and partially
        # releasing claims. Reconcile idle/ownership before idempotent release.
        if a.recover_stopped(): return {'state':'stopped'}
        plan=a.load_active_plan()
        if plan is None: raise PlanError('no_active_plan')
        a.save_state('stopping',plan,None)
        try:
            a.stop_and_confirm(plan)
        except Exception as exc:
            text=str(exc)
            a.save_state('uncertain',plan,text if re.fullmatch(r'[a-z0-9_]{1,96}',text) else type(exc).__name__)
            raise
        a.save_state('stopped',plan,None)
        a.release_all()
        return {'state':'stopped'}
