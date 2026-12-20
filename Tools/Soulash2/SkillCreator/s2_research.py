"""Read-only, build-specific evidence and link checks for Soulash 2 skills."""
import hashlib
import json
import math
from pathlib import Path
import re

TABLES = {"passives.json": "passive", "ability_stackers.json": "stacker",
          "ability_amplifiers.json": "amplifier"}
STACK_LINKS = {"stacker", "effect_per_stack", "stacker_to_dot", "turn_damage_to_stacks",
               "on_attack_stack", "on_damage_type_stack", "stamina_on_stack_consume"}
SPELL_LINKS = {"on_attack_cast", "trigger_ability_on_cast", "aura", "on_max_stacks_cast"}
NEED_VALUES = {"effect_per_stack", "consume_tick_damage", "turn_damage_to_stacks", "stacker_to_dot"}
# These are documented by ExtraEffects and MagicScaling in the extender,
# with distinct scope from the native evidence. They do not apply to passives.
ABILITY_EXTENSIONS = {"critical_hit", "slow", "repeat_chance", "apply_chance",
                      "stacker_target", "stackers", "triggers", "trigger_ability",
                      "summon_magic_stacker", "summon_magic_ratio", "knockback_magic", "bleed_magic"}
ROW_EXTENSIONS = {"critical_hit", "slow", "target_resistance"}
AMPLIFIER_EXTENSIONS = ROW_EXTENSIONS | {"repeat_chance", "apply_chance"}


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def digest(path):
    with path.open("rb") as stream:
        h = hashlib.sha256()
        for block in iter(lambda: stream.read(1048576), b""):
            h.update(block)
        return h.hexdigest()


def rules(root):
    header = root / "plugins/common/effect_values_rules.hpp"
    source = header.read_text(encoding="utf-8")

    def table(name):
        match = re.search(r"\b" + name + r"\s*\[\]\s*=\s*\{(.*?)\};", source, re.S)
        if not match:
            raise ValueError(f"Missing {name} in {header}")
        return re.sub(r"//[^\n]*", "", match[1])

    def pairs(name):
        return {k: int(n, 0) for k, n in re.findall(r'"(\w+)",\s*(0x[\da-fA-F]+|\d+)', table(name))}

    ids = pairs("EffectIds")
    secondary = dict(re.findall(r'"(\w+)",\s*\w+,\s*Encoding::(\w+)', table("SecondaryEffects")))
    third = pairs("ThirdEffects")
    targets = pairs("Targets")
    damage = {v: i for i, v in enumerate(re.findall(r'"(\w*)"', table("DamageTypes"))) if v}
    if not all((ids, secondary, third, targets, damage)) or secondary.keys() != pairs("SecondaryEffects").keys():
        raise ValueError("Incomplete EffectValues tables")
    for key, number in {**pairs("SecondaryEffects"), **third}.items():
        if ids.setdefault(key, number) != number:
            raise ValueError(f"Inconsistent effect id for {key}")
    return dict(header_sha256=digest(header), ids=ids, secondary=secondary,
                third=third, targets=targets, damage=damage)


def valid(value, encoding, spec):
    number = type(value) in (int, float) and math.isfinite(value)
    whole = number and int(value) == value and -2147483648 <= value <= 2147483647
    if encoding == "Float":
        return number
    if encoding == "Int":
        return whole
    if encoding == "Target" and whole:
        return value >= 0
    options = {"DamageType": spec["damage"], "EffectName": spec["ids"],
               "Target": spec["targets"], "TickKind": ("heal", "damage")}
    return isinstance(value, str) and value in options.get(encoding, ())


def records(folder, linked):
    files = {}
    roots = [folder, folder / "extender/variants"] if linked else [folder]
    for root in roots:
        for path in [*(root / "abilities").rglob("*.json"), *(root / f for f in TABLES)]:
            if path.is_file():
                files[path.relative_to(root).as_posix().lower()] = path
    for name, path in sorted(files.items()):
        kind = TABLES.get(name, "ability")
        data = read(path)
        for row in data if isinstance(data, list) else [data]:
            if not isinstance(row, dict) or "id" not in row:
                raise ValueError(f"Expected {kind} record with id in {path}")
            yield kind, path.relative_to(folder).as_posix(), row


def effects(kind, row):
    if kind == "ability":
        for field in ("effects", "effects_keys"):
            for key, value in (row.get(field) or {}).items():
                yield field, key, {"value": value}
    else:
        field = "bonuses" if kind == "amplifier" else "effects"
        for entry in row.get(field) or []:
            yield field, entry["effect"], entry


def audit(folder, linked, core, spec, tags=None, evidence=None):
    rows = list(records(folder, linked))
    known = {k: {str(r["id"]) for kind, _, r in core + rows if kind == k}
             for k in ("ability", "stacker")}
    path = folder / "extender/ability_values.json"
    values = read(path)["abilities"] if linked and path.exists() else {}
    findings, links, seen = [], [], set()

    def report(message, category="encoding"):
        findings.append(dict(file=file, owner=owner, effect=key, issue=message, category=category))

    for kind, file, row in rows:
        owner = str(row["id"])
        entries = list(effects(kind, row))
        if row.get("on_max_stacks_cast"):
            entries.append(("on_max_stacks_cast", "on_max_stacks_cast", {"value": row["on_max_stacks_cast"]}))
        for field, key, entry in entries:
            value = entry.get("value")
            targets = []
            if kind == "ability" and key in ("turn_damage_to_stacks", "stacker") and field != "effects_keys":
                report(f"Put {key} in effects_keys; it takes a stacker ID")
            if kind == "ability" and key == "stacker_count" and field != "effects":
                report("Put stacker_count in effects; it takes a number")
            if evidence is not None and field != "on_max_stacks_cast":
                card = evidence.get(key, {})
                ext = key in {"ability": ABILITY_EXTENSIONS, "stacker": ROW_EXTENSIONS,
                              "amplifier": AMPLIFIER_EXTENSIONS, "passive": set()}[kind]
                if ext:
                    if not linked:
                        report("Extender-only effect; plain mode ignores it", "extension")
                else:
                    kinds = {"ability": ("ability_key",) if field == "effects_keys" else ("ability",),
                             "amplifier": ("amplifier",), "stacker": ("stacker", "amplifier"),
                             "passive": ("passive",)}[kind]
                    strong = any(card.get("catalog", {}).get(k, {}).get("confidence") in ("vanilla", "docs") for k in kinds)
                    observed = f"{kind}.{field}" in card.get("core", {})
                    parsed = kind != "passive" and key in (spec or {}).get("ids", {})
                    if not (strong or observed or parsed):
                        report("No vanilla, documented or matching parser evidence for this field", "evidence-review")
            if key == "sense" and tags is not None:
                if field != "effects_keys" or str(value) not in tags:
                    report("Check effects_keys.sense against character tag IDs", "tag")
                else:
                    links.append(dict(owner=owner, effect=key, target="tag", id=value, name=tags[str(value)]))
            if linked and kind == "ability" and key in ("stackers", "trigger_ability", "triggers", "apply_chance"):
                target = "stacker" if key == "stackers" else "ability"
                for item in value if isinstance(value, list) else [value]:
                    ref = item.get(target, item.get("value")) if isinstance(item, dict) else item
                    if isinstance(ref, str) and ref.startswith("cast_ability_on_hit:"):
                        ref = ref.split(":", 1)[1]
                    if isinstance(ref, str):
                        targets.append((target, ref))
            if key in STACK_LINKS:
                targets.append(("stacker", value))
            if linked and kind == "ability" and key == "summon_magic_stacker":
                targets.append(("stacker", value))
            if key in SPELL_LINKS:
                targets.append(("ability", value))
            if key == "trigger_ability_on_cast":
                targets.append(("ability", entry.get("secondary_value")))
            if key == "apply_chance" and kind != "ability" and str(value).startswith("cast_ability_on_hit:"):
                targets.append(("ability", value.split(":", 1)[1]))
            for target, ref in targets:
                links.append(dict(owner=owner, effect=key, target=target, id=ref))
                if str(ref) not in known[target]:
                    report(f"{target} {ref!r} absent from this mod and core_2", "reference")
            if kind == "passive":
                continue
            if kind == "stacker" and key == "cast_ability":
                report("Check on_max_stacks_cast instead of a cast_ability effect")
            if kind == "ability":
                seen.add((owner, key))
                entry = values.get(owner, {}).get(key, {})
                if not entry and key in NEED_VALUES:
                    report("No intrinsic extra values. Check sockets or EffectValues", "socket-review")
                if not entry:
                    continue
            if kind != "ability" and key in ("resistance", "resistance_percent") and "third_value" in entry:
                report("Damage type belongs in secondary_value")
            if not spec:
                continue
            for slot, encoding in (("secondary_value", spec["secondary"].get(key)),
                                   ("third_value", "Float" if key in spec["third"] else None)):
                if not encoding:
                    if kind == "ability" and slot in entry:
                        report(f"EffectValues does not parse {slot}")
                    continue
                if slot not in entry:
                    if key in NEED_VALUES:
                        report(f"Missing {slot} ({encoding})")
                elif kind == "ability" and not valid(entry[slot], encoding, spec):
                    report(f"{slot} expects {encoding}, got {entry[slot]!r}")
    file = "extender/ability_values.json"
    for owner, entries in values.items():
        for key in entries:
            if (owner, key) not in seen:
                report("No matching ability effect")
    return dict(records=len(rows), links=links, findings=findings)


def build(game, mods, pattern, extender):
    import s2_paths
    from s2_mine_effects import mine_all
    catalog = mine_all()
    spec = rules(extender) if extender else None
    core_dir = s2_paths.core2_dir(game)
    core = list(records(core_dir, False))
    messages = read(core_dir / "messages.json")
    message_ids = {r["id"]: r for r in messages["ability"]}
    evidence = {}
    for fx in catalog["effects"]:
        evidence.setdefault(fx["id"], {}).setdefault("catalog", {})[fx["kind"]] = {
            k: fx[k] for k in ("confidence", "sources", "count")}
    for kind, file, row in core:
        for field, key, entry in effects(kind, row):
            group = evidence.setdefault(key, {}).setdefault("core", {})
            sample = group.setdefault(f"{kind}.{field}", dict(count=0, file=file, owner=row["id"], example=entry))
            sample["count"] += 1
    if spec:
        for key, number in spec["ids"].items():
            evidence.setdefault(key, {})["parser"] = dict(id=number, secondary=spec["secondary"].get(key),
                                                           third="Float" if key in spec["third"] else None)
            if number in message_ids:
                evidence[key]["engine_message"] = message_ids[number]
        for key in ABILITY_EXTENSIONS | AMPLIFIER_EXTENSIONS:
            plugin = "MagicScaling" if key in ("knockback_magic", "bleed_magic") else "ExtraEffects"
            evidence.setdefault(key, {})["extension"] = dict(plugin=plugin, kinds=[
                kind for kind, keys in (("ability", ABILITY_EXTENSIONS), ("amplifier", AMPLIFIER_EXTENSIONS),
                                        ("stacker", ROW_EXTENSIONS)) if key in keys])
    tags = read(core_dir / "character.json")["tags"]
    result = dict(version=(game / "version.txt").read_text().strip(),
                  exe_sha256=digest(s2_paths.soulash2_exe(game)), workshop=catalog["workshop_mods"],
                  sense_tags={str(t["id"]): t["name"] for t in tags}, effects=evidence,
                  engine_messages={k: messages[k] for k in ("ability", "passive_effects", "damage_type",
                                                           "ability_target", "component_type", "tag")},
                  effect_values=spec, mods={})
    for folder in sorted(mods.glob(pattern)):
        if folder.is_dir() and folder != core_dir:
            mod_tags = result["sense_tags"].copy()
            if (folder / "character.json").is_file():
                mod_tags.update({str(t["id"]): t["name"] for t in read(folder / "character.json").get("tags", [])})
            result["mods"][folder.name] = {mode: audit(folder, mode == "linked", core, spec, mod_tags, evidence)
                                           for mode in ("plain", "linked")}
    return result


def run(args):
    import s2_paths
    game = s2_paths.soulash2_root()
    data = build(game, args.mods_dir or s2_paths.mods_dir(game), args.mod, args.extender)
    if args.output:
        args.output.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.effect:
        if args.effect not in data["effects"]:
            print(f"No evidence for {args.effect}")
            return 1
        card = dict(data["effects"][args.effect])
        if args.effect == "sense":
            card["tags"] = data["sense_tags"]
        print(json.dumps(card, indent=2))
    else:
        print(data["version"], len(data["effects"]), "effect names,", len(data["sense_tags"]), "tags")
        for name, modes in data["mods"].items():
            for mode, row in modes.items():
                print(name, mode, len(row["links"]), "links,", len(row["findings"]), "findings")
                for f in row["findings"]:
                    print(" ", f["category"], f["file"], f["owner"], f["effect"], f["issue"])
    return 0


def register(sub):
    parser = sub.add_parser("research", help="Compare core evidence, EffectValues and mod links")
    parser.add_argument("--extender", type=Path, help="Extender source checkout")
    parser.add_argument("--mods-dir", type=Path, help="Alternative folder containing mod directories")
    parser.add_argument("--mod", default="arendeth_*", help="Mod directory glob")
    parser.add_argument("--effect", help="Display one effect's evidence")
    parser.add_argument("--output", type=Path, help="Save full JSON report")
    parser.set_defaults(func=run)
