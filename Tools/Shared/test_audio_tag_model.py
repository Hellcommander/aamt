import unittest
from unittest.mock import Mock
import numpy as np
from audio_asset_library import AudioLibrary


class TagModelTests(unittest.TestCase):
    def setUp(self):
        lib = self.lib = AudioLibrary('.', '.')
        lib.records = [Mock(tags=[t], archetypes=[]) for t in ('rain', 'wind')]
        for record in lib.records:
            record.name = record.tags[0]
        lib.tag_vectors = np.eye(2, 384, dtype=np.float32)
        lib._clap = Mock(ok=False)
        lib._tags = Mock(dim=384)
        lib._tags.name = 'all-MiniLM-L6-v2'
        lib._tags.embed.return_value = lib.tag_vectors[1]

    def test_mixed_and_legacy_indexes(self):
        for model in ('hash-384', ''):
            with self.subTest(model=model):
                self.lib.tag_model = model
                hit = self.lib.search_text('rain')[0]
                self.assertEqual(hit.score, 1)
                self.assertEqual(hit.via, 'lexical')
                self.lib._tags.embed.assert_not_called()
                with self.assertRaisesRegex(ValueError, 'rebuild-tags'):
                    self.lib._tags_for_append()

    def test_matching_index(self):
        self.lib.tag_model = self.lib._tags.name
        self.assertIs(self.lib._tags_for_append(), self.lib._tags)
        self.assertEqual(self.lib.search_text('rain')[0].via, 'tag')
        self.lib._tags.embed.assert_called_once_with('rain')

    def test_rebuild(self):
        lib = self.lib
        lib.load = Mock()
        lib.save = Mock()
        lib.tag_model = 'hash-384'
        lib._tags.embed_many.return_value = lib.tag_vectors.copy()
        self.assertEqual(lib.rebuild_tags()['previous'], 'hash-384')
        self.assertEqual(lib.search_text('rain')[0].via, 'tag')
        lib.save.assert_called_once()
