import unittest

import question_route as q


def ask(text):
    return [{'role': 'user', 'content': text}]


class ClassifyTests(unittest.TestCase):
    def test_short_plain_questions_are_simple(self):
        for text in ('Hallo', 'Wie heißt die Hauptstadt von Frankreich?', 'What is the capital of Japan?', 'Wer war Albert Einstein?',
                     'Was ist 2+2?', 'Nenne eine Farbe.', 'Wie heißt der größte Planet?', 'Is water wet?', 'Guten Morgen, wie geht es dir?'):
            self.assertEqual(q.classify(ask(text)), ('simple', 'short_plain'), text)

    def test_work_for_the_large_model_is_hard(self):
        cases = {
            'Erkläre mir, wie eine Wärmepumpe funktioniert.': 'task_word',
            'Warum ist der Himmel blau?': 'task_word',
            'Why is the sky blue?': 'task_word',
            'Write a haiku about rain.': 'task_word',
            'Schreibe ein Gedicht über den Herbst.': 'task_word',
            'How does a transformer work?': 'task_word',
            'Make a plan for my week.': 'task_word',
            'Was ist 17 * 23?': 'arithmetic',
            'Wie viel sind 15 % von 80?': 'arithmetic',
            'Was ist 2+3*4?': 'arithmetic',
            'Was macht print(x) hier?': 'code',
            'Was bedeutet `ls -la`?': 'code',
            'Wer bist du? Und was kannst du?': 'several_parts',
            'Ich bin müde. Es regnet. Was nun?': 'several_parts',
            'Zeile eins\nZeile zwei': 'long',
            'wort ' * 40: 'long',
        }
        for text, reason in cases.items():
            self.assertEqual(q.classify(ask(text)), ('hard', reason), text)

    def test_context_and_instructions_go_to_the_large_model(self):
        self.assertEqual(q.classify([{'role': 'system', 'content': 'Antworte kurz.'}, {'role': 'user', 'content': 'Hallo'}]), ('hard', 'system_prompt'))
        talk = [{'role': 'user', 'content': 'Hallo'}, {'role': 'assistant', 'content': 'Hi'}, {'role': 'user', 'content': 'Und dann?'}]
        self.assertEqual(q.classify(talk), ('hard', 'conversation'))
        for bad in (None, [], ['x'], [{'role': 'user'}], [{'role': 'user', 'content': '  '}], [{'role': 'assistant', 'content': 'x'}]):
            self.assertEqual(q.classify(bad)[0], 'hard', bad)


class ChooseTests(unittest.TestCase):
    def test_simple_goes_to_the_smaller_model_and_the_rest_to_the_larger(self):
        small, large = 105_000_000, 4_372_812_000
        self.assertEqual(q.choose(ask('Hallo'), small, large), {'side': 'copies', 'kind': 'simple', 'reason': 'short_plain'})
        self.assertEqual(q.choose(ask('Warum ist der Himmel blau?'), small, large)['side'], 'split')
        # the other way round: the large model runs as copies, the small one is split
        self.assertEqual(q.choose(ask('Hallo'), large, small)['side'], 'split')
        self.assertEqual(q.choose(ask('Warum ist der Himmel blau?'), large, small)['side'], 'copies')

    def test_models_of_the_same_class_are_not_rerouted(self):
        # Qwythos 9B as a copy and Mistral 7B split, as they ran on 04.12.2026
        self.assertIsNone(q.choose(ask('Hallo'), 5_780_091_040, 4_372_812_000))
        for sizes in ((None, 1), (1, None), (0, 5), (5, -1), (1.5, 9), (True, 9)):
            self.assertIsNone(q.choose(ask('Hallo'), *sizes), sizes)


if __name__ == '__main__':
    unittest.main()
