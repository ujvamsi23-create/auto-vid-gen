import unittest
from pathlib import Path
from unittest.mock import patch

from src.cinema import archive, shots


class CinemaTests(unittest.TestCase):
    def test_continuous_chapters_one_title_each(self):
        chapters = [{'chapter_title': str(i), 'narration': 'A coastal town near the sea.'} for i in range(3)]
        timeline = list(shots({'chapters': chapters}, {0: 0, 1: 752, 2: 1456}, 2198, [], 30))
        self.assertEqual([n for a,b,*_ in timeline for n in range(a,b)], list(range(2198)))
        self.assertEqual([(item[0], item[-1]) for item in timeline if item[-1]], [(0,'0'), (752,'1'), (1456,'2')])
        self.assertEqual({item[2] for item in timeline}, {0,2})

    @patch('src.cinema.pages')
    def test_no_unrelated_search_fallback(self, pages):
        self.assertEqual(archive({'source_url':'https://example.com/wiki/Example'},Path('.')), ([],None))
        pages.assert_not_called()

    @patch('src.cinema.requests.get')
    @patch('src.cinema.pages')
    def test_reject_missing_license(self, pages, get):
        pages.side_effect = [[{'images':[{'title':'File:Ship.jpg'}]}],
                             [{'imageinfo':[{'width':1920,'height':1080,'thumburl':'https://upload.wikimedia.org/example'}]}]]
        self.assertEqual(archive({'source_url':'https://en.wikipedia.org/wiki/Ship'},Path('.')), ([],None))
        get.assert_not_called()

    def test_use_archive_and_motion_in_same_chapter(self):
        photos = [(str(i),'wave','credit') for i in range(5)]
        p = {'chapters':[{'chapter_title':'Strait','narration':'The sea'}]}
        timeline = list(shots(p,{0:0},720,photos,30))
        self.assertEqual([s[2] for s in timeline],[0,1,2,1])
        self.assertNotEqual(timeline[1][3],timeline[3][3])
