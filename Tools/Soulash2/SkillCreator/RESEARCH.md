# SkillCreator research

Run from SkillCreator with the game path configured as usual.

~~~powershell
python s2_skill_cli.py research --extender D:\soulash-extender-and-detailed-logger --output catalog/research.json
python s2_skill_cli.py research --effect sense
python s2_skill_cli.py research --mod arendeth_baromancy --mods-dir C:\staging
python -m unittest test_research
~~~

The scan mines the current game, docs, workshop and executable using the same miner as `mine`. It leaves the authoring catalog unchanged. Only --output writes a report. The report includes build and executable hash, source categories, per-field core examples, character tag IDs, raw core message tables (including passive, damage, target and component enums) and two link graphs per mod. The default directory glob is arendeth_*. Message labels describe engine enum entries; their spelling alone does not establish JSON parser keys.

Supply --extender to parse plugins/common/effect_values_rules.hpp without executing the checkout. The header hash identifies the parser revision independently of the installed game. Its IDs and value encodings describe what EffectValues accepts. They do not prove that the installed DLL matches the checkout or that a gameplay getter runs. For example the header uses nature at index 5 and skips index 8. Do not copy those names into unrelated damage fields. Workshop usage and executable strings alone cannot establish engine support.

Plain reads base files. Linked overlays matching relative paths from extender/variants, includes new helpers and reads extender/ability_values.json. This models selected files, without testing runtime activation. References resolve within one mod plus core_2. Check external dependencies before changing missing IDs. A socket-review finding means the ability lacks intrinsic values. An amplifier may supply them. Encoding findings identify suspicious fields for review, including misplaced stacker IDs/counts. An extension finding identifies a documented extender-only effect in plain mode. Evidence-review identifies fields that lack matching indexed evidence; this is a research lead, not proof a field is ignored. The scan covers ability files, passives, stackers and amplifiers, not every game system. A clean report cannot replace an in-game test.

For sense, the report lists every core character tag and its ID, including magic (3 on 0.10.7.1). Use the ID string in effects_keys.sense; the display name is not an interchangeable value.
