"""Does switching the model's thinking off make simple answers faster? Sends the same three short tasks to a
llama.cpp server twice: as it is, and with thinking disabled through the chat template.
usage: think_ab.py HOST:PORT [MAX_TOKENS]"""
import json
import sys
import time
import urllib.request

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
TASKS = [('fakt', 'Wie heißt die Hauptstadt von Österreich? Antworte mit einem Wort.', lambda t: 'wien' in t.lower()),
         ('rechnen', 'Wie viel ist 17 mal 23? Antworte nur mit der Zahl.', lambda t: '391' in t),
         ('wochentage', 'Nenne genau drei Wochentage, die mit dem Buchstaben D oder M beginnen, als Liste mit Kommas getrennt und sonst nichts.',
          lambda t: sum(w in t.lower() for w in ('montag', 'dienstag', 'mittwoch', 'donnerstag')) == 3)]


def ask(base, prompt, limit, extra):
    body = dict({'messages': [{'role': 'user', 'content': prompt}], 'max_tokens': limit, 'temperature': 0, 'seed': 1, 'cache_prompt': False}, **extra)
    began = time.monotonic()
    request = urllib.request.Request(base + '/v1/chat/completions', data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
    with OPENER.open(request, timeout=900) as r:
        obj = json.loads(r.read())
    message = obj['choices'][0]['message']
    return message.get('content') or '', message.get('reasoning_content') or '', obj.get('timings') or {}, time.monotonic() - began, obj['choices'][0].get('finish_reason')


base = 'http://' + sys.argv[1]
limit = int(sys.argv[2]) if len(sys.argv) > 2 else 400
for label, extra in (('thinking as the model does', {}), ('thinking switched off', {'chat_template_kwargs': {'enable_thinking': False}})):
    for name, prompt, check in TASKS:
        try:
            content, reasoning, timings, seconds, finish = ask(base, prompt, limit, extra)
            print('%-27s %-10s %s %6.1f s %4s tokens (%d characters of thinking) %s | %r' % (label, name, 'right' if check(content) else 'WRONG', seconds, timings.get('predicted_n'),
                                                                                           len(reasoning), finish, content.strip()[:60]), flush=True)
        except Exception as exc:
            print('%-27s %-10s error %s' % (label, name, type(exc).__name__ + ': ' + str(exc)[:80]), flush=True)
