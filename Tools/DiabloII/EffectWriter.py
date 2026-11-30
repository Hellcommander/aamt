"""Writes new Diablo II: Resurrected effect files (.particles, PopcornFX baked, runtime 2.9.5).

PopcornBaked / EffectEdit / EffectLooks can only change an existing effect. This module builds a
NEW effect file: an empty effect (the skeleton: a game file with no layers) plus groups of layers
taken from any game effects, wired into a graph of its own. The layers keep their compiled wiring
(stream fields, renderer inputs, payloads); what they draw and how they move is then made the mod's
own by editing the written file with the usual tools (EffectEdit recipes / EffectLooks rules for
textures, meshes, colours and constants, PopcornBaked `asm` / PopcornVm.assemble for the scripts).

    import EffectWriter as W
    w = W.Writer(game)                                     # EffectEdit.Game (or None: the corpus/archive)
    w.group('root', 'data/hd/vfx/presets/effects/basic.particles', 'Root')            # spawned at start
    w.group('glow', 'data/hd/vfx/particles/overlays/object/horadric_light/fx_horadric_light.particles',
            '#1', parent=('root', 'Signal'))               # spawned by the root group's Signal
    data = w.write()                                        # bytes; validated, round-trip checked

A group is named by any layer of its source (its name, or '#<slot>' for a graph slot). The writer
takes that layer's chain of spawners up to the layer that the effect start or a `Signal` spawns
(the group's head), the layer itself and everything it spawns; with `only` (layer names) siblings
the chain does not lead to are left out. The head is spawned by `parent`: 'start' (the effect
starts it) or (other group, event name) (an event that group's layers emit, normally 'Signal').
A head that reads a payload (layer f11) can only be re-parented to an event whose payload has the
same layout (checked: names and types). Effect attributes the layers read ('__a_<name>') are
declared from their source effects by name.

The format (from the study of the game's 2206 files, 2026-11-29; details and counts in
README.md "Writing new effects (EffectWriter.py)" and EffectFormat-FINDINGS.md): the graph holds entry slots, layer slots (layer
object, the event slots that spawn it, the ones it emits) and event slots (name, emitting slot: none
for slot 0, -1 for the effect start; the slots spawned); every object reachable from #1 through the reference
fields in REFS; strings rebuilt in the game's order (class names first, then strings by first
use). The PC copy is built first; Switch/PS4/PS5 get deep copies and share the PC entry and event
slots, as every game file does.

    python EffectWriter.py build <spec.json> --out <file.particles>
        spec: {"skeleton": "<path>" (optional), "groups": [{"name", "source", "layer", "parent": "start" |
               ["<group>", "<event>"], "only": [layer names] (optional), "alone": true (optional)}]}
    python EffectWriter.py layers <file.particles>     the graph: slots, layers, events (to pick groups)
    python EffectWriter.py selftest [--count N]        rebuild game effects from their own groups and
                                                       compare object for object
"""
import argparse
import json
import os
import struct
import sys

import PopcornBaked as P

SKELETON = 'data/hd/vfx/particles/env/act1/catacombs/fx_catacombs_dustmotes_10x10.particles'
CORPUS = os.path.join(os.environ.get('LOCALAPPDATA', ''), 'D2RModAssets', 'particles_corpus')

# Fields that hold object numbers (A: counted lists, F: fixed; 0 = none), string indices, and
# localised strings (u32 count, count x (4-byte language tag, u32 string)). Corpus-wide, 2026-11-29.
REFS = {
    ('CParticleEffect', 1), ('CParticleEffect', 3), ('CParticleAttributeList', 0),
    ('CLayerGraphCompileCache', 2), ('CLayerGraphCompileCache', 3), ('CLayerGraphCompileCache', 4),
    ('CLayerGraphCompileCache_LayerSlot', 0),
    ('CLayerCompileCache', 2), ('CLayerCompileCache', 3), ('CLayerCompileCache', 5), ('CLayerCompileCache', 7),
    ('CLayerCompileCache', 8), ('CLayerCompileCache', 9), ('CLayerCompileCache', 11),
    ('CLayerCompileCacheEvent', 2), ('CLayerCompileCacheRenderer', 1), ('CLayerCompileCacheRenderer', 2),
    ('CLayerCompileCacheSampler', 1),
}
STRS = {
    ('CCompilerBlobCache', 0), ('CCompilerBlobCache', 5), ('CCompilerBlobCache', 6),
    ('CLayerCompileCache', 20), ('CLayerCompileCacheAttrib', 0), ('CLayerCompileCacheEvent', 0),
    ('CLayerCompileCacheEventPayload', 0), ('CLayerCompileCacheRenderer', 4),
    ('CLayerCompileCacheRendererParticleInput', 2), ('CLayerCompileCacheRendererProperty', 0),
    ('CLayerCompileCacheRendererProperty', 3), ('CLayerCompileCacheSampler', 0), ('CLayerGraphCompileCache', 0),
    ('CLayerGraphCompileCache_EntrySlot', 0), ('CLayerGraphCompileCache_EventSlot', 0),
    ('CParticleAttributeDeclaration', 0), ('CParticleNodePinIn', 0), ('CParticleNodePinIn', 10), ('CParticleNodePinOut', 0),
}
LOCSTRS = {('CParticleAttributeDeclaration', 2), ('CParticleAttributeDeclaration', 3),
           ('CParticleNodeSamplerData_Curve', 0), ('CParticleNodeSamplerData_Turbulence', 0)}


class WriteError(Exception):
    pass


# ---------------------------------------------------------------------------
# An object graph with references as nodes and strings as text (lossless lift / lower)
# ---------------------------------------------------------------------------
class Node:
    """fields: [fid, tag, data, kind]: tag 'ref' (list of Node/None), 'str' (list of text/None),
    'loc' ((count, [(tag bytes, text)], tail)), 'raw' (payload bytes); kind 'A' or 'F' for ref/str."""

    def __init__(self, cls, fields, origin=''):
        self.cls, self.fields, self.origin = cls, fields, origin

    def get(self, fid):
        for f in self.fields:
            if f[0] == fid:
                return f
        return None

    def refs(self, fid):
        f = self.get(fid)
        return [] if f is None or f[1] != 'ref' else [x for x in f[2] if x is not None]

    def set(self, fid, tag, data, kind=None):
        f = self.get(fid)
        if f is None:
            self.fields.append([fid, tag, data, kind])
            self.fields.sort(key=lambda x: x[0])
        else:
            f[1], f[2] = tag, data
            if kind is not None:
                f[3] = kind

    def drop(self, fid):
        self.fields = [f for f in self.fields if f[0] != fid]

    def text(self, fid):
        f = self.get(fid)
        return None if f is None or f[1] != 'str' else f[2][0]

    def ints(self, fid):
        """A raw field as a list of int32 (a counted list when its length says so)."""
        f = self.get(fid)
        if f is None or f[1] != 'raw':
            return []
        p = f[2]
        if len(p) >= 4 and (len(p) - 4) % 4 == 0 and struct.unpack_from('<I', p, 0)[0] == (len(p) - 4) // 4:
            return list(struct.unpack_from('<%di' % ((len(p) - 4) // 4), p, 4))
        return list(struct.unpack('<%di' % (len(p) // 4), p))

    def __repr__(self):
        return '<%s %s>' % (self.cls, self.origin)


def _ints(o, fid, p):
    kind, _ = P.schema()[o.cls_name][fid]
    body = p[4:] if kind == 'A' else p
    return kind, list(struct.unpack('<%di' % (len(body) // 4), body))


def _pack(kind, vals):
    body = struct.pack('<%di' % len(vals), *vals)
    return struct.pack('<I', len(vals)) + body if kind == 'A' else body


def _raw_list(vals):
    return struct.pack('<I', len(vals)) + struct.pack('<%di' % len(vals), *vals)


def lift(baked, name=''):
    """Baked -> [Node] in file order (lossless: lower(lift(b)) gives the same bytes)."""
    nodes = [Node(o.cls_name, None, '%s#%d' % (name, o.number)) for o in baked.objects]
    for o, nd in zip(baked.objects, nodes):
        if o.fields is None:
            raise WriteError('%s: object %d (%s) is not decoded' % (name, o.number, o.cls_name))
        fields = []
        for fid, p in o.fields:
            key = (o.cls_name, fid)
            if key in REFS:
                kind, vals = _ints(o, fid, p)
                fields.append([fid, 'ref', [nodes[v - 1] if v > 0 else None for v in vals], kind])
            elif key in STRS:
                kind, vals = _ints(o, fid, p)
                fields.append([fid, 'str', [baked.strings[v] if v >= 0 else None for v in vals], kind])
            elif key in LOCSTRS:
                cnt, = struct.unpack_from('<I', p, 0)
                items = [(p[4 + 8 * k:8 + 8 * k], baked.strings[struct.unpack_from('<I', p, 8 + 8 * k)[0]]) for k in range(cnt)]
                fields.append([fid, 'loc', (cnt, items, p[4 + 8 * cnt:]), 'F'])
            else:
                fields.append([fid, 'raw', p, None])
        nd.fields = fields
    return nodes


def lower(nodes, template):
    """[Node] in file order -> file bytes (header words from `template`, a game file's bytes)."""
    number = {}
    for i, nd in enumerate(nodes):
        if id(nd) in number:
            raise WriteError('%r is listed twice' % nd)
        number[id(nd)] = i + 1
    strings, index = [], {}

    def sidx(s):
        if s not in index:
            index[s] = len(strings)
            strings.append(s)
        return index[s]

    for nd in nodes:
        sidx(nd.cls)
    records = []
    for nd in nodes:
        out = []
        for f in nd.fields:
            fid, tag, data = f[0], f[1], f[2]
            if tag == 'ref':
                missing = [x for x in data if x is not None and id(x) not in number]
                if missing:
                    raise WriteError('%r f%d refers to %r, which is not written' % (nd, fid, missing[0]))
                payload = _pack(f[3], [0 if x is None else number[id(x)] for x in data])
            elif tag == 'str':
                payload = _pack(f[3], [-1 if s is None else sidx(s) for s in data])
            elif tag == 'loc':
                cnt, items, tail = data
                payload = struct.pack('<I', cnt) + b''.join(t + struct.pack('<I', sidx(s)) for t, s in items) + tail
            else:
                payload = data
            out.append((fid, payload))
        records.append((nd.cls, out))
    b = P.Baked(template)
    b.strings = strings
    b.objects = [P.Obj(b, i + 1, index[cls], [[fid, p] for fid, p in fields], None) for i, (cls, fields) in enumerate(records)]
    return b.encode()


def closure(node, skip=()):
    """Every node reachable from `node` through references (itself included); `skip` = (class,
    field) pairs not followed."""
    seen, stack, out = set(), [node], []
    while stack:
        nd = stack.pop()
        if id(nd) in seen:
            continue
        seen.add(id(nd))
        out.append(nd)
        for f in nd.fields:
            if f[1] == 'ref' and (nd.cls, f[0]) not in skip:
                stack += [x for x in f[2] if x is not None]
    return out


def deep_copy(nodes, suffix):
    """Copies of `nodes`; references among them point at the copies, others stay."""
    m = {id(nd): Node(nd.cls, None, nd.origin + suffix) for nd in nodes}
    for nd in nodes:
        m[id(nd)].fields = [[f[0], f[1], [m.get(id(x), x) if x is not None else None for x in f[2]] if f[1] == 'ref' else f[2]] + f[3:]
                            for f in nd.fields]
    return [m[id(nd)] for nd in nodes]


# ---------------------------------------------------------------------------
# A source effect and its PC graph
# ---------------------------------------------------------------------------
class Source:
    def __init__(self, data, name):
        self.name = name
        self.data = data
        self.nodes = lift(P.Baked(data), name)
        self.effect = self.nodes[0]
        graphs = self.effect.refs(1)
        if not graphs:
            raise WriteError('%s has no graph' % name)
        self.graph = next((g for g in graphs if g.text(0) == 'PC'), graphs[0])
        self.slots = self.graph.refs(3)
        self.events = []        # (name, emitting slot or -1, [target slots])
        for k, ev in enumerate(self.graph.refs(4)):
            emitter = ev.ints(1)            # absent = slot 0; the effect start (event 0) has -1
            self.events.append((ev.text(0), emitter[0] if emitter else 0, ev.ints(2)))
        self.layers = [s.refs(0)[0] if s.refs(0) else None for s in self.slots]
        self.attrs = {a.text(0): a for a in (self.effect.refs(3)[0].refs(0) if self.effect.refs(3) else [])}

    def layer_name(self, j):
        lay = self.layers[j]
        return lay.text(20) if lay is not None else None

    def slot(self, ref):
        """A slot by '#<n>' or by its layer's name (the first slot with that name)."""
        if isinstance(ref, int):
            return ref
        if ref.startswith('#'):
            j = int(ref[1:])
            if not 0 <= j < len(self.slots):
                raise WriteError('%s has no slot %s (%d slots)' % (self.name, ref, len(self.slots)))
            return j
        for j in range(len(self.slots)):
            if self.layer_name(j) == ref:
                return j
        raise WriteError('%s has no layer named "%s" (layers: %s)' % (self.name, ref, ', '.join('#%d %s' % (j, self.layer_name(j)) for j in range(len(self.slots)))))

    def spawned_by(self, j):
        """[(event index, event name)] of the events that spawn slot j."""
        return [(k, name) for k, (name, _, targets) in enumerate(self.events) if j in targets]

    def head_of(self, j):
        """The chain [head, ..., j]: up through spawning events until the effect start or a Signal."""
        chain = [j]
        seen = {j}
        while True:
            parents = self.spawned_by(chain[0])
            if not parents:
                raise WriteError('%s: slot #%d is spawned by nothing' % (self.name, chain[0]))
            k, name = parents[0]
            emitter = self.events[k][1]
            if emitter == -1 or name == 'Signal':
                return chain
            if emitter in seen:
                raise WriteError('%s: spawn loop at slot #%d' % (self.name, emitter))
            seen.add(emitter)
            chain.insert(0, emitter)

    def below(self, j):
        """Every slot slot j spawns, directly or not (itself included)."""
        out, stack = [], [j]
        while stack:
            s = stack.pop()
            if s in out:
                continue
            out.append(s)
            for name, emitter, targets in self.events:
                if emitter == s:
                    stack += targets
        return out

    def describe(self):
        lines = []
        for j in range(len(self.slots)):
            by = ', '.join('%s from %s' % (n or 'start', '#%d' % self.events[k][1] if self.events[k][1] >= 0 else 'the effect start')
                           for k, n in self.spawned_by(j))
            emits = ', '.join('%s -> %s' % (n, ' '.join('#%d' % t for t in targets)) for n, e, targets in self.events if e == j)
            lines.append('#%-3d %-34s spawned by: %s%s' % (j, self.layer_name(j), by or '-', ('; emits ' + emits) if emits else ''))
        return '\n'.join(lines)


def payload_layout(event):
    """An event's payload as [(name, raw type data)] (for compatibility checks)."""
    if event is None:
        return None
    return [(p.text(0), tuple((f[0], f[2]) for f in p.fields if f[1] == 'raw')) for p in event.refs(2)]


# ---------------------------------------------------------------------------
# The writer
# ---------------------------------------------------------------------------
class Group:
    def __init__(self, name, source, head, slots, parent):
        self.name, self.source, self.head, self.slots, self.parent = name, source, head, slots, parent


class Writer:
    def __init__(self, game=None, skeleton=SKELETON):
        self.game = game
        self.skeleton_path = skeleton
        self.groups = []
        self._sources = {}

    def read(self, path):
        if os.path.isfile(path):
            return open(path, 'rb').read()
        rel = path.replace('\\', '/')
        rel = rel[5:] if rel.lower().startswith('data/') else rel
        corpus = os.path.join(CORPUS, rel.replace(':', '_').replace('/', '__'))
        if os.path.isfile(corpus):
            return open(corpus, 'rb').read()
        if self.game is None:
            raise WriteError('not found (and no game given): %s' % path)
        return self.game.read(path)

    def source(self, path):
        if path not in self._sources:
            self._sources[path] = Source(self.read(path), os.path.basename(path))
        return self._sources[path]

    def group(self, name, source, layer, parent='start', only=None, alone=False):
        """Takes `layer` of `source` with its spawner chain and everything below it (with `only`:
        just the branches leading to those layers; with `alone`: only the chain down to `layer`,
        nothing it spawns) as group `name`, spawned by `parent`."""
        if any(g.name == name for g in self.groups):
            raise WriteError('a group "%s" already exists' % name)
        src = self.source(source)
        j = src.slot(layer)
        chain = src.head_of(j)
        head = chain[0]
        slots = src.below(head)
        if alone:
            slots = list(chain)
        elif only:
            keep = set(chain)
            for want in only:
                w = src.slot(want)
                keep.update(src.head_of(w))
                keep.update(src.below(w))
            slots = [s for s in slots if s in keep]
        slots.sort()
        if head in slots:
            slots.remove(head)
        slots.insert(0, head)
        if parent != 'start' and (not isinstance(parent, (list, tuple)) or len(parent) != 2):
            raise WriteError('parent is "start" or (group, event name)')
        self.groups.append(Group(name, src, head, slots, parent if parent == 'start' else tuple(parent)))
        return self

    def write(self):
        skel_data = self.read(self.skeleton_path)
        skel = lift(P.Baked(skel_data), 'skeleton')
        effect = skel[0]
        attr_list = effect.refs(3)[0]
        graphs = effect.refs(1)
        if not graphs or graphs[0].text(0) != 'PC':
            raise WriteError('the skeleton has no PC graph first')
        if graphs[0].refs(3):
            raise WriteError('the skeleton has layers; use an empty effect')
        pc = graphs[0]
        start = pc.refs(4)[0]
        entry0 = pc.refs(2)[0]
        # New slot numbers: the groups' slots in order.
        new_slot = {}
        slots = []                                   # (group, source slot)
        for g in self.groups:
            for s in g.slots:
                if (id(g), s) in new_slot:
                    continue
                new_slot[(id(g), s)] = len(slots)
                slots.append((g, s))
        by_name = {g.name: g for g in self.groups}
        # Events: 0 = the effect start; then every event a written slot emits in its source, in
        # source order per group, targets mapped (targets left out of the group dropped), plus the
        # heads of groups whose parent is that (group, event).
        events = [(None, -1, [new_slot[(id(g), g.head)] for g in self.groups if g.parent == 'start'])]
        for g in self.groups:
            for name, emitter, targets in g.source.events:
                if emitter < 0 or (id(g), emitter) not in new_slot:
                    continue
                mapped = [new_slot[(id(g), t)] for t in targets if (id(g), t) in new_slot]
                mapped += [new_slot[(id(c), c.head)] for c in self.groups if c.parent == (g.name, name)]
                events.append((name, new_slot[(id(g), emitter)], mapped))
        for c in self.groups:
            if c.parent == 'start':
                continue
            pg, pev = c.parent
            if pg not in by_name:
                raise WriteError('group "%s": no group "%s" to spawn it' % (c.name, pg))
            if not any(name == pev and emitter >= 0 and slots[emitter][0] is by_name[pg] for name, emitter, _ in events):
                raise WriteError('group "%s": group "%s" emits no event "%s"' % (c.name, pg, pev))
            self._check_payload(c, by_name[pg], pev)
        # Layer objects and what they own (each object once; payload events are the layer's own).
        owned_of = {}
        claimed = set()
        layer_nodes = []
        for g, s in slots:
            lay = g.source.layers[s]
            if lay is None:
                raise WriteError('%s: slot #%d has no layer' % (g.source.name, s))
            if id(lay) in owned_of:
                layer_nodes.append(lay)              # a layer shared by several slots
                continue
            group_nodes = closure(lay)
            own = [nd for nd in sorted(group_nodes, key=lambda nd: g.source.nodes.index(nd)) if id(nd) not in claimed]
            if own and own[0] is not lay:
                own.remove(lay)
                own.insert(0, lay)
            for nd in own:
                claimed.add(id(nd))
            owned_of[id(lay)] = own
            layer_nodes.append(lay)
        # Attributes the layers read: declared by name from their sources.
        have = {a.text(0) for a in attr_list.refs(0)}
        new_attrs = []
        for (g, s), lay in zip(slots, layer_nodes):
            for rec in lay.refs(3):
                n = rec.text(0) or ''
                if n.startswith('__a_') and n[4:] not in have:
                    decl = g.source.attrs.get(n[4:])
                    if decl is None:
                        raise WriteError('%s: layer "%s" reads attribute %s, which its effect does not declare' % (g.source.name, lay.text(20), n[4:]))
                    new_attrs.append(deep_copy([decl], '>attr')[0])
                    have.add(n[4:])
        if new_attrs:
            attr_list.set(0, 'ref', attr_list.refs(0) + new_attrs, 'A')
        # Event and entry slots (PC; the consoles share them).
        ev_nodes = [start]
        entries = [entry0]
        for k, (name, emitter, targets) in enumerate(events):
            ev = start if k == 0 else Node('CLayerGraphCompileCache_EventSlot', [], '>event%d' % k)
            if k:
                ev.set(0, 'str', [name], 'F')
                if emitter:                          # slot 0 is written as no field, as the game does
                    ev.set(1, 'raw', struct.pack('<i', emitter))
                ev_nodes.append(ev)
            if targets:
                ev.set(2, 'raw', _raw_list(targets))
            else:
                ev.drop(2)
            if k and name == 'Signal':
                en = Node('CLayerGraphCompileCache_EntrySlot', [], '>entry%d' % k)
                en.set(0, 'str', [layer_nodes[emitter].text(20)], 'F')
                en.set(1, 'raw', struct.pack('<i', k))
                entries.append(en)
        ins = {j: [] for j in range(len(slots))}
        outs = {j: [] for j in range(len(slots))}
        for k, (name, emitter, targets) in enumerate(events):
            for t in targets:
                ins[t].append(k)
            if k and emitter >= 0:
                outs[emitter].append(k)
        order = [effect, attr_list] + list(attr_list.refs(0))
        all_owned = []
        for lay in layer_nodes:
            if id(lay) in owned_of and owned_of[id(lay)] not in all_owned:
                all_owned.append(owned_of[id(lay)])
        for gi, gr in enumerate(graphs):
            block = [gr]
            if gi == 0:
                copy = {id(nd): nd for own in all_owned for nd in own}
                block += entries + ev_nodes
            else:
                flat = [nd for own in all_owned for nd in own]
                copies = deep_copy(flat, '>' + (gr.text(0) or str(gi)))
                copy = {id(a): b for a, b in zip(flat, copies)}
            gr.set(2, 'ref', list(entries), 'A')
            gr.set(4, 'ref', list(ev_nodes), 'A')
            slot_nodes = []
            written = set()
            for j, lay in enumerate(layer_nodes):
                sn = Node('CLayerGraphCompileCache_LayerSlot', [], '>slot%d>%s' % (j, gr.text(0)))
                sn.set(0, 'ref', [copy[id(lay)]], 'F')
                if ins[j]:
                    sn.set(1, 'raw', _raw_list(ins[j]))
                if outs[j]:
                    sn.set(2, 'raw', _raw_list(outs[j]))
                slot_nodes.append(sn)
                block.append(sn)
                if id(lay) not in written:
                    written.add(id(lay))
                    block += [copy[id(nd)] for nd in owned_of[id(lay)]]
            gr.set(3, 'ref', slot_nodes, 'A')
            order += block
        data = lower(order, skel_data)
        baked = P.Baked(data)
        problems = baked.validate()
        if problems:
            raise WriteError('the written effect does not validate: %s' % problems[:3])
        if P.Baked(data).encode() != data:
            raise WriteError('the written effect does not round-trip')
        return data

    def _check_payload(self, child, parent_group, event):
        head = child.source.layers[child.head]
        incoming = head.refs(11)
        if not incoming:
            return
        want = payload_layout(incoming[0])
        for s in parent_group.slots:
            lay = parent_group.source.layers[s]
            for ev in lay.refs(5) if lay is not None else []:
                if ev.text(0) == event:
                    if payload_layout(ev) == want:
                        return
                    raise WriteError('group "%s": its head reads a payload laid out %s, but %s of group "%s" sends %s'
                                     % (child.name, want, event, parent_group.name, payload_layout(ev)))
        raise WriteError('group "%s": no layer of group "%s" declares the event "%s" it should be spawned by' % (child.name, parent_group.name, event))


# ---------------------------------------------------------------------------
# Checks and command line
# ---------------------------------------------------------------------------
def canonical(baked, lo, hi):
    """Objects lo < n < hi with references as (class, position in the range) and strings as text."""
    out = []
    for o in baked.objects[lo:hi - 1]:
        fields = []
        for fid, p in o.fields:
            key = (o.cls_name, fid)
            if key in REFS:
                _, vals = _ints(o, fid, p)
                fields.append((fid, tuple((baked.obj(v).cls_name, v - lo) if lo <= v < hi else ('outside', baked.obj(v).cls_name) if v else None for v in vals)))
            elif key in STRS:
                _, vals = _ints(o, fid, p)
                fields.append((fid, tuple(baked.strings[v] if v >= 0 else None for v in vals)))
            else:
                fields.append((fid, p.hex()))
        out.append((o.cls_name, tuple(fields)))
    return out


def selftest(count):
    """Rebuilds game effects whose graph has one head (the effect start spawns one layer) from that
    group alone and compares the PC copies object for object (the layer slots and the order of
    owned objects may legitimately differ in files with shared layers; those are counted apart)."""
    names = sorted(n for n in os.listdir(CORPUS) if n.endswith('.particles'))
    tried = same = differ = skipped = 0
    bad = []
    for n in names:
        if tried >= count:
            break
        try:
            src = Source(open(os.path.join(CORPUS, n), 'rb').read(), n)
        except (WriteError, ValueError, struct.error):
            skipped += 1
            continue
        heads = [j for j in range(len(src.slots)) if any(src.events[k][1] == -1 for k, _ in src.spawned_by(j))]
        if len(heads) != 1 or len({id(x) for x in src.layers}) != len(src.layers):
            skipped += 1
            continue
        tried += 1
        try:
            w = Writer()
            w._sources[n] = src
            w.group('all', n, '#%d' % heads[0])
            if len(w.groups[0].slots) != len(src.slots):
                skipped += 1
                tried -= 1
                continue
            out = w.write()
        except WriteError as e:
            bad.append((n, str(e)[:120]))
            differ += 1
            continue
        a, b = P.Baked(out), P.Baked(src.data)
        if canonical(a, *a.platform_range('PC')) == canonical(b, *b.platform_range('PC')):
            same += 1
        else:
            differ += 1
            if len(bad) < 8:
                bad.append((n, 'PC copy differs'))
    print('%d rebuilt: %d identical PC copies, %d different; %d skipped (several heads, shared layers or undecoded)' % (tried, same, differ, skipped))
    for n, why in bad[:8]:
        print('  %s: %s' % (n, why))
    return 0 if differ == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    b = sub.add_parser('build')
    b.add_argument('spec')
    b.add_argument('--out', required=True)
    b.add_argument('--game')
    l = sub.add_parser('layers')
    l.add_argument('file')
    l.add_argument('--game')
    t = sub.add_parser('selftest')
    t.add_argument('--count', type=int, default=300)
    args = ap.parse_args(argv)
    game = None
    if getattr(args, 'game', None):
        import EffectEdit
        game = EffectEdit.Game(args.game)
    try:
        if args.cmd == 'selftest':
            return selftest(args.count)
        if args.cmd == 'layers':
            w = Writer(game)
            print(w.source(args.file).describe())
            return 0
        spec = json.load(open(args.spec, encoding='utf-8'))
        w = Writer(game, spec.get('skeleton', SKELETON))
        for g in spec['groups']:
            parent = g.get('parent', 'start')
            w.group(g['name'], g['source'], g['layer'], parent if parent == 'start' else tuple(parent), g.get('only'), g.get('alone', False))
        data = w.write()
        with open(args.out, 'wb') as f:
            f.write(data)
        print('%s: %d bytes, %d objects, %d groups' % (args.out, len(data), len(P.Baked(data).objects), len(w.groups)))
        return 0
    except WriteError as e:
        print('error: %s' % e, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
