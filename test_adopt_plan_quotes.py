"""Plan quotes must come from the cited transcript segments (punctuation/case-insensitive)."""
import unittest

import adopt_video as video

SEGMENTS = [{'id': 'S0006', 'text': 'Fourth, schedule it with a launch agent.'},
            {'id': 'S0007', 'text': 'that runs the script every night at 2 in the morning.'},
            {'id': 'S0008', 'text': 'Fifth, keep only the last 7 backups.'},
            {'id': 'S0009', 'text': 'At the end of the script, delete any dated folder older than 7 days.'}]


def plan(quote, refs):
    return {'title': 'Nightly backup', 'goal': 'Back up nightly.', 'skill_name': 'nightly-backup',
            'skill_description': 'Use to set up a nightly backup.', 'inputs': ['project folder'],
            'success_criteria': ['a dated copy exists'], 'open_questions': [],
            'steps': [{'title': 'Schedule', 'action': 'Add a launch agent.', 'deliverable': 'plist',
                       'check': 'runs at 2am', 'evidence': refs, 'quote': quote}]}


class PlanQuoteTests(unittest.TestCase):
    def ok(self, quote, refs):
        return video.VideoStore.validate_plan(plan(quote, refs), SEGMENTS)

    def bad(self, quote, refs):
        with self.assertRaises(video.VideoError):
            video.VideoStore.validate_plan(plan(quote, refs), SEGMENTS)

    def test_quote_across_a_segment_break_is_accepted(self):
        self.ok('schedule it with a launch agent that runs the script every night at 2', ['S0006', 'S0007'])

    def test_ellipsis_joins_ordered_parts_from_cited_segments(self):
        self.ok('keep only the last 7 backups... delete any dated folder older than 7 days', ['S0008', 'S0009'])
        self.ok('Keep only the last 7 backups … older than 7 days.', ['S0008', 'S0009'])

    def test_exact_quote_still_accepted(self):
        self.ok('Fifth, keep only the last 7 backups.', ['S0008'])

    def test_invented_words_are_rejected(self):
        self.bad('keep only the last 30 backups', ['S0008'])
        self.bad('schedule it with cron every night', ['S0006', 'S0007'])

    def test_quote_from_an_uncited_segment_is_rejected(self):
        self.bad('delete any dated folder older than 7 days', ['S0008'])

    def test_parts_out_of_order_are_rejected(self):
        self.bad('older than 7 days... keep only the last 7 backups', ['S0008', 'S0009'])

    def test_empty_or_unknown_refs_are_rejected(self):
        self.bad('keep only the last 7 backups', [])
        self.bad('keep only the last 7 backups', ['S9999'])
        self.bad('...', ['S0008'])


if __name__ == '__main__':
    unittest.main()
