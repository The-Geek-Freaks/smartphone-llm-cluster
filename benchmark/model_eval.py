"""Speed and capability check of one model that is already loaded on a phone.

The same twelve tasks for every model, each with an answer a program can check, so
models can be compared without anyone's taste. Runs against the phone's own
OpenAI-compatible port. Nothing the model writes is executed.

Usage: python3 -B model_eval.py HOST[:PORT] [--label NAME] [--out FILE] [--max-tokens 400]
"""
import argparse
import json
import re
import statistics
import sys
import time
import urllib.request

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

NEEDLE_TEXT = (
    'Protokoll der Werkstattbesprechung. Zuerst ging es um die neue Absauganlage, die im Frühjahr eingebaut werden soll. '
    'Herr Albers berichtete, dass die Lieferung der Rohre sich verzögert. Danach wurde der Dienstplan für die Feiertage besprochen; '
    'zwei Kollegen übernehmen die Bereitschaft. Frau Demir wies darauf hin, dass der Schlüssel für den Lagerraum B jetzt im grauen Schrank '
    'neben der Stempeluhr hängt und nicht mehr im Büro. Anschließend sprach die Runde über die Inventur. Die Zählung der Schrauben '
    'und Kleinteile soll an zwei Samstagen stattfinden. Es wurde beschlossen, für die Hebebühne einen Wartungsvertrag abzuschließen. '
    'Der Azubi fragte nach einem zweiten Satz Drehmomentschlüssel; die Anschaffung wurde vertagt. Zum Schluss erinnerte der Meister '
    'an die Sicherheitsunterweisung am ersten Montag des Monats und an die neue Regel, ölige Lappen nur noch in die rote Tonne zu werfen. ')


def answer_text(text):
    """What the model says after its thinking, if it thinks out loud."""
    text = re.sub(r'(?s)<think>.*?</think>', '', text or '')
    text = re.sub(r'(?s)^.*?</think>', '', text)
    return text.strip()


def numbers(text):
    return [int(x) for x in re.findall(r'-?\d+', text.replace('.', '').replace(',', ''))]


def json_object(text):
    match = re.search(r'(?s)\{.*\}', text)
    if not match:
        return None
    try:
        value = json.loads(match.group(0))
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def has(*words):
    return lambda text: all(w.lower() in text.lower() for w in words)


def check_json_city(text):
    obj = json_object(text)
    return bool(obj and str(obj.get('stadt', '')).lower() == 'hamburg' and obj.get('fluss', '').lower() == 'elbe' and set(obj) == {'stadt', 'fluss'})


def check_tool_call(text):
    obj = json_object(text)
    if not obj:
        return False
    args = obj.get('arguments') or obj.get('parameters') or {}
    return obj.get('name') == 'licht_schalten' and isinstance(args, dict) and str(args.get('raum', '')).lower() == 'küche' and args.get('an') is False


def check_extract(text):
    obj = json_object(text)
    return bool(obj and str(obj.get('datum')) in ('2026-03-14', '14.03.2026') and obj.get('betrag') in (249.9, '249,90', '249.90', 249.90))


TASKS = [
    ('fakt_ein_wort', 'Antworte mit genau einem Wort. Wie heißt die Hauptstadt von Österreich?', lambda t: re.sub(r'[^a-zäöüß]', '', t.lower()) == 'wien'),
    ('rechnen', 'Wie viel ist 17 mal 23? Antworte nur mit der Zahl.', lambda t: 391 in numbers(t)),
    ('textaufgabe', 'Ein Zug fährt um 14:35 Uhr ab und braucht 2 Stunden und 50 Minuten. Um wie viel Uhr kommt er an? Antworte nur mit der Uhrzeit im Format HH:MM.', lambda t: '17:25' in t),
    ('logik', 'Anna ist größer als Ben. Ben ist größer als Clara. Dora ist kleiner als Clara. Wer ist am kleinsten? Antworte nur mit dem Namen.', lambda t: 'dora' in t.lower() and 'anna' not in t.lower()),
    ('json', 'Gib ausschließlich ein JSON-Objekt mit genau den Schlüsseln "stadt" und "fluss" aus: die zweitgrößte Stadt Deutschlands und der große Fluss, an dem sie liegt.', check_json_city),
    ('werkzeugaufruf', 'Dir steht dieses Werkzeug zur Verfügung: licht_schalten(raum: string, an: boolean). Der Nutzer sagt: "Mach bitte das Licht in der Küche aus." '
                       'Antworte ausschließlich mit einem JSON-Objekt der Form {"name": ..., "arguments": {...}}.', check_tool_call),
    ('code_lesen', 'Was gibt dieses Python-Programm aus? Antworte nur mit der Ausgabe.\n\nwerte = [3, 8, 1, 9, 4]\nergebnis = sum(x for x in werte if x % 2 == 1) * len(werte)\nprint(ergebnis)', lambda t: 65 in numbers(t)),
    ('code_schreiben', 'Schreibe eine Python-Funktion ist_palindrom(text), die Groß- und Kleinschreibung und Leerzeichen ignoriert. Nur der Code, keine Erklärung.',
     lambda t: 'def ist_palindrom' in t and ('[::-1]' in t or 'reversed' in t) and ('lower()' in t or 'casefold()' in t) and ('replace' in t or 'isalnum' in t or 'split' in t or 'join' in t)),
    ('extraktion', 'Lies den Text und gib ausschließlich ein JSON-Objekt mit "datum" (Format JJJJ-MM-TT) und "betrag" (Zahl in Euro) aus.\n\n'
                   'Text: "Sehr geehrter Herr Kranz, die Rechnung Nr. 4471 vom 14. März 2026 über 249,90 Euro ist noch offen. Bitte überweisen Sie bis Monatsende."', check_extract),
    ('uebersetzen', 'Übersetze ins Englische, nur die Übersetzung: "Der Schraubenzieher liegt unter dem Tisch neben der Leiter."', lambda t: has('screwdriver', 'table', 'ladder')(t)),
    ('nadel_im_text', NEEDLE_TEXT * 2 + '\n\nFrage: Wo hängt der Schlüssel für den Lagerraum B? Antworte in einem kurzen Satz.', lambda t: 'grau' in t.lower() and 'schrank' in t.lower()),
    ('anweisung_genau', 'Nenne genau drei Wochentage, die mit dem Buchstaben D oder M beginnen, als Liste mit Kommas getrennt und sonst nichts.',
     lambda t: len([w for w in re.split(r'[,\n]+', t.strip().strip('.')) if w.strip()]) == 3 and all(w.strip().lower() in ('montag', 'dienstag', 'mittwoch', 'donnerstag') for w in re.split(r'[,\n]+', t.strip().strip('.')) if w.strip())),
]


def chat(base, prompt, max_tokens, timeout, think=True):
    body = {'messages': [{'role': 'user', 'content': prompt}], 'max_tokens': max_tokens, 'temperature': 0, 'seed': 1, 'cache_prompt': False}
    if not think:
        body['chat_template_kwargs'] = {'enable_thinking': False}   # the model answers without its thinking phase
    body = json.dumps(body).encode()
    began = time.monotonic()
    with OPENER.open(urllib.request.Request(base + '/v1/chat/completions', data=body, headers={'Content-Type': 'application/json'}), timeout=timeout) as r:
        obj = json.loads(r.read())
    message = obj['choices'][0]['message']
    return message.get('content') or '', message.get('reasoning_content') or '', obj.get('timings') or {}, time.monotonic() - began, obj['choices'][0].get('finish_reason')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('host'); ap.add_argument('--label', default=''); ap.add_argument('--out', default=''); ap.add_argument('--max-tokens', type=int, default=400); ap.add_argument('--timeout', type=int, default=600)
    ap.add_argument('--only', default='', help='comma-separated task names; default: all tasks')
    ap.add_argument('--no-think', action='store_true', help='switch the thinking phase of the model off')
    a = ap.parse_args()
    wanted = [x for x in a.only.split(',') if x]
    unknown = [x for x in wanted if x not in [t[0] for t in TASKS]]
    if unknown:
        ap.error('unknown task: ' + ', '.join(unknown))
    base = 'http://' + (a.host if ':' in a.host else a.host + ':8080')
    props = json.loads(OPENER.open(base + '/props', timeout=10).read())
    model = str(props.get('model_alias') or props.get('model_path') or '').rsplit('/', 1)[-1]
    rows = []
    for name, prompt, check in TASKS:
        if wanted and name not in wanted:
            continue
        try:
            content, reasoning, timings, seconds, finish = chat(base, prompt, a.max_tokens, a.timeout, think=not a.no_think)
            answer = answer_text(content)
            row = {'task': name, 'pass': bool(check(answer)), 'seconds': round(seconds, 1), 'prompt_tokens': timings.get('prompt_n'), 'output_tokens': timings.get('predicted_n'),
                   'prompt_tps': round(timings.get('prompt_per_second') or 0, 1), 'decode_tps': round(timings.get('predicted_per_second') or 0, 2), 'finish': finish,
                   'thinking_chars': len(reasoning) + len(content) - len(answer), 'answer': answer[:160]}
        except Exception as exc:
            row = {'task': name, 'pass': False, 'error': type(exc).__name__ + ': ' + str(exc)[:100]}
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    ok = [r for r in rows if 'error' not in r]
    summary = {'label': a.label or model, 'model': model, 'host': a.host, 'passed': sum(1 for r in rows if r['pass']), 'tasks': len(rows), 'errors': len(rows) - len(ok),
               'decode_tps_median': round(statistics.median([r['decode_tps'] for r in ok if r['decode_tps']]), 2) if ok else None,
               'prompt_tps_median': round(statistics.median([r['prompt_tps'] for r in ok if r['prompt_tps']]), 1) if ok else None,
               'seconds_total': round(sum(r['seconds'] for r in ok), 1), 'seconds_per_task_median': round(statistics.median([r['seconds'] for r in ok]), 1) if ok else None,
               'output_tokens_total': sum(r.get('output_tokens') or 0 for r in ok), 'cut_off': sum(1 for r in ok if r.get('finish') == 'length'),
               'context': (props.get('default_generation_settings') or {}).get('n_ctx'), 'observed_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
    print(json.dumps({'summary': summary}, ensure_ascii=False))
    if a.out:
        with open(a.out, 'w', encoding='utf8') as f:
            json.dump({'summary': summary, 'tasks': rows}, f, indent=1, ensure_ascii=False)
    return 0


if __name__ == '__main__':
    sys.exit(main())
