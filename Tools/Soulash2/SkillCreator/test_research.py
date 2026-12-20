import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from s2_research import audit, valid


class ResearchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.spec = dict(secondary={"effect_per_stack": "EffectName"}, third={"effect_per_stack": 102},
                         ids={"bleed": 46}, damage={"nature": 5}, targets={"self": 5})

    def write(self, path, data):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(data), encoding="utf-8")

    def scan(self, linked=True):
        return audit(self.root, linked, [], self.spec, {"3": "magic"})

    def test_full_variant_and_new_helper(self):
        self.write("abilities/main.json", dict(id="main", effects_keys=dict(aura="missing")))
        self.write("extender/variants/abilities/main.json", dict(id="main", effects=dict(triggers=[{"ability": "aux"}])))
        self.write("extender/variants/abilities/helper.json", dict(id="aux", effects_keys=dict(sense="3")))
        self.assertEqual(len(self.scan(False)["findings"]), 1)
        linked = self.scan()
        self.assertEqual(linked["records"], 2)
        self.assertFalse(linked["findings"])
        self.assertEqual({link["id"] for link in linked["links"]}, {"aux", "3"})

    def test_wrong_namespace(self):
        self.write("abilities/main.json", dict(id="a", effects=dict(stackers=[dict(stacker="a")])))
        self.assertEqual(self.scan()["findings"][0]["category"], "reference")

    def test_effect_values(self):
        self.write("ability_stackers.json", [dict(id="s")])
        self.write("abilities/main.json", dict(id="a", effects=dict(effect_per_stack="s")))
        self.assertEqual(self.scan()["findings"][0]["category"], "socket-review")
        for value, count in [(True, 1), (0.25, 0)]:
            self.write("extender/ability_values.json", dict(abilities=dict(a=dict(
                effect_per_stack=dict(secondary_value="bleed", third_value=value)))))
            self.assertEqual(len(self.scan()["findings"]), count)

    def test_domains(self):
        for kind, good, bad in [("Target", "self", -1), ("DamageType", "nature", "none"),
                                ("Int", 1, 0.25), ("TickKind", "heal", "bleed"),
                                ("EffectName", "bleed", "made_up")]:
            self.assertTrue(valid(good, kind, self.spec))
            self.assertFalse(valid(bad, kind, self.spec))

    def test_mapping_fields(self):
        self.write("ability_stackers.json", [dict(id="s")])
        self.write("abilities/main.json", dict(id="a", effects=dict(turn_damage_to_stacks="s"),
                                              effects_keys=dict(stacker_count=5, sense="magic")))
        findings = self.scan()["findings"]
        self.assertEqual(sum(x["category"] == "encoding" for x in findings), 2)
        self.assertTrue(any(x["category"] == "tag" for x in findings))

    def test_extension_evidence_and_nested_reference(self):
        self.write("abilities/main.json", dict(id="a", effects=dict(
            apply_chance=dict(value="cast_ability_on_hit:missing", secondary_value=0.1))))
        plain = audit(self.root, False, [], self.spec, {}, {})
        self.assertEqual(plain["findings"][0]["category"], "extension")
        linked = audit(self.root, True, [], self.spec, {}, {})
        self.assertEqual(linked["findings"][0]["category"], "reference")


if __name__ == "__main__":
    unittest.main()
