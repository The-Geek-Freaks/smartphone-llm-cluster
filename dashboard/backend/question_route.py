"""The switch "simple question -> fast model".

With one model running as copies and another one split over phones, a short plain question is answered by
the smaller, faster model and everything else by the larger one. The decision is made from the text alone,
by the fixed rules below; no model is asked to judge the question, so the switch costs no time.

The rules lean to one side on purpose: a question wrongly called hard only costs time, a question wrongly
called simple costs the quality of the answer.
"""
import re

# The smaller model must be clearly smaller. Two models of about the same size are the same class, and
# then every request stays where it was sent.
MAX_SIZE_RATIO = 0.6
MAX_QUESTION_CHARS = 160
MAX_QUESTION_WORDS = 28

# Beginnings of words that announce work a small model does badly: reasoning, writing, code, arithmetic.
STEMS = ('erklär', 'erläuter', 'begründ', 'warum', 'wieso', 'weshalb', 'beweis', 'analys', 'vergleich', 'unterschied', 'schreib', 'verfass',
         'formulier', 'entwirf', 'entwerf', 'entwickl', 'programm', 'skript', 'script', 'funktion', 'berechn', 'rechne', 'löse', 'lösung',
         'schritt', 'zusammenfass', 'fasse', 'übersetz', 'tabelle', 'gedicht', 'geschichte', 'aufsatz', 'debug', 'fehler', 'optimier',
         'bewert', 'beurteil', 'diskutier', 'vorteil', 'nachteil', 'strategie', 'konzept', 'ausführlich', 'detail', 'prozent', 'wurzel',
         'explain', 'prove', 'proof', 'analy', 'compar', 'differen', 'write', 'draft', 'compose', 'implement', 'calculat', 'comput', 'solve',
         'summar', 'translat', 'table', 'poem', 'story', 'essay', 'error', 'optimi', 'evaluat', 'discuss', 'strateg', 'design', 'percent',
         'reason', 'refactor', 'review')
# Whole words only, because they also begin harmless words ("Planet", "listen to").
WORDS = ('why', 'plan', 'pläne', 'plans', 'liste', 'listen', 'list', 'lists', 'code', 'bug', 'bugs', 'step', 'steps', 'pros', 'cons',
         'sql', 'regex', 'json', 'python', 'java', 'javascript', 'rust', 'bash')
PHRASES = ('how does', 'how do ', 'how would', 'how can', 'how should', 'wie funktioniert', 'wie kann', 'wie würde', 'wie sollte', 'wie geht das', 'wie macht man')

TASK = re.compile(r'\b(?:%s)|\b(?:%s)\b|%s' % ('|'.join(STEMS), '|'.join(WORDS), '|'.join(re.escape(p) for p in PHRASES)), re.IGNORECASE)
CODE = re.compile(r'[`{}<>;\\]|==|=>|\(\)|\w+\(\w*\)')
MATH = re.compile(r'\d{2,}\s*[-+*/×÷^]\s*\d|\d\s*[-+*/×÷^]\s*\d{2,}|\d\s*[-+*/×÷^]\s*\d\s*[-+*/×÷^]|[%√]')
SENTENCE_END = re.compile(r'[.!?]+(?=\s+\S)')


def classify(messages):
    """('simple' | 'hard', reason) for a chat request's messages. The reason names the rule that decided."""
    if not isinstance(messages, list) or not messages or any(not isinstance(m, dict) for m in messages):
        return 'hard', 'unreadable'
    if any(m.get('role') == 'system' for m in messages):
        return 'hard', 'system_prompt'          # instructions to follow need the capable model
    if len(messages) != 1 or messages[0].get('role') != 'user':
        return 'hard', 'conversation'           # a follow-up is short and still depends on what came before
    text = messages[0].get('content')
    if not isinstance(text, str) or not text.strip():
        return 'hard', 'unreadable'
    text = text.strip()
    if len(text) > MAX_QUESTION_CHARS or len(text.split()) > MAX_QUESTION_WORDS or '\n' in text:
        return 'hard', 'long'
    if CODE.search(text):
        return 'hard', 'code'
    if MATH.search(text):
        return 'hard', 'arithmetic'
    if TASK.search(text):
        return 'hard', 'task_word'
    if text.count('?') > 1 or len(SENTENCE_END.findall(text)) > 1:
        return 'hard', 'several_parts'
    return 'simple', 'short_plain'


def choose(messages, copies_bytes, split_bytes):
    """Which of the two running models answers: {'side': 'copies' | 'split', 'kind', 'reason'}, or None.

    copies_bytes and split_bytes are the file sizes of the model that runs as copies and of the model that
    is split over phones. None when a size is unknown or the two models are too close in size to tell a
    fast one from a capable one.
    """
    sizes = (copies_bytes, split_bytes)
    if any(type(x) is not int or x <= 0 for x in sizes) or min(sizes) > MAX_SIZE_RATIO * max(sizes):
        return None
    small, large = ('copies', 'split') if copies_bytes < split_bytes else ('split', 'copies')
    kind, reason = classify(messages)
    return {'side': small if kind == 'simple' else large, 'kind': kind, 'reason': reason}
