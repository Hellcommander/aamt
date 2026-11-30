# PopcornFX baked effects (.particles, runtime 2.9.5): what a writer needs

Format study of 2026-11-29 over the game's 2206 effect files (45,076 layers in all platform
copies, 18,260 in PC copies). "VERIFIED n/m" = holds in n of m cases corpus-wide; GUESS = not
proven. Proof script: fxwriter_proof.py (strategy A below), output out\fx_transplant_test.particles.

## Corrections to the toolkit's current notes

- RendererParticleInput **f2 is a string index** (the input's name), not a field object.
- LayerSlot **f0 is the layer's object number**, not a string.
- A script's role is its own **f1** (0 spawn, 4 update, 5 second update compile, 3 extra stage,
  1/2 rare), not its position in the layer's f9 (786 of 18,260 PC layers differ). EffectEdit's
  SCRIPT_ROLES-by-position is wrong for those.
- Layer **f17 is a flag mask** (per-script requirement bits; bit 8 = calls `view.*`, VERIFIED
  45,076/45,076), not the parent layer.

## 1. Renderer inputs (CLayerCompileCacheRendererParticleInput)

- **f1 = index into the layer's field list** (layer f2). VERIFIED 290,038 inputs, no type mismatch.
- **f0 = the role.** >= 100: the material's named inputs in order (f2 name string, f3 type).
  Built-in (< 100): 0 Position (float3, every renderer); 1 Size (float; billboard, ribbon) or Scale
  (float3; mesh, decal); 2 Enabled (bool, from `effect.isRenderingEnabled` in update); 3 AxisScale;
  4 Axis; 5 AxisUp; 6 Rotation; 7 Size2 (float2, with EnableSize2D); 8 ribbon axis; 9 ribbon SelfID
  and 10 ParentID (built-in fields 4, 5); 11/12 triangle vertices; 13 mesh submesh; 14 orientation
  (quaternion). Matches BillboardingMode: 0/1 -> {0,1,2,6}; 2/3/4 -> {0,1,2,4}; 5 -> {0,1,2,4,5,6}.
- **Renderer f0 = kind** (VERIFIED): 0 billboard (15,607), 1 ribbon (1,752), 2 mesh (4,163),
  3 triangle, 4 decal, 5 light (2,852, incl. 709 Diablo_Decal), 6 sound.
- Several inputs can share one field (constant fields are deduplicated by value).

## 2. Stream fields (CLayerCompileCacheField)

- **f0 = 0x80000000 + field id.** Ids 0-6 built-in; a script's digit external N (hex) is field id
  7+N. VERIFIED 1,055,319 uses, no type mismatch.
- Built-in: 0 lifeRatio; 1 invLife; 2 killed flag (exactly when a script calls `self.kill`);
  3 always present, unknown; 4 SelfID (every event-emitting layer); 5 ParentID; 6 random seed
  (exactly when a script loads RandContext).
- **f1 type**: 1 bool, 5 bool (id 2 only), 25 int, 26 int2, 28 int4, 31 float, 32 float2,
  33 float3, 34 float4, 36 quaternion (= VM operand type - 1).
- **f3 = bit mask.** Bit 4: a constant field, f4 = its index into layer f0 (8 lanes per constant;
  VERIFIED 168,797). Bits 8/16/32 only on float3: 57 on points (position), 49 on directions
  (GUESS: how the effect transform applies).
- **f5 = index of a value-range record** in layer f1 (64 bytes: min, min-valid mask, max,
  max-valid mask); equal ranges share a record. VERIFIED 44,530/45,076 layers.
- Script externals: the f4 record's word 2 is 4 for a stream field, 2 for a constant (VERIFIED).
  Every custom field is named by at least one script.

## 3. Scripts and spawning

- Script f1 kinds: 0 spawn (exactly one per layer), 4 update, 5 second update compile (4 and 5
  always paired; identical in 39,053/42,684, else only register allocation differs), 3 extra stage
  (5,352 layers), 1/2 rare.
- **Layer f16 = OR of (1 << kind)** of its scripts. VERIFIED 45,076/45,076. Recompute on change.
- Spawning: effect start (event slot 0) spawns Root/Neutral once; Root's update drives
  `samplerEventStream:generate` and kicks `Signal`; Signal spawns the top-level layers. Continuous
  emission: an EventMultiplier layer (rate generator) kicks `__e_Child` with a payload that the
  child's spawn script reads (`extractPayloadElement*`). A single persistent sprite: invLife
  constant 0, killed when the effect stops.
- Minimum billboard layer: spawn + update (4) + update (5).

## 4. Graph linkage

- CLayerGraphCompileCache: f2 entry slots, f3 layer slots (one per graph layer index), f4 event
  slots, f6 always `1 3 4 0`.
- **LayerSlot j**: f0 the layer object; f1 the event slots that spawn it; f2 the event slots it
  emits. VERIFIED 8,820/8,820 graphs. Several slots can share one layer object.
- **EventSlot k**: f0 name; f1 the emitting slot (-1 for slot 0 = effect start); f2 the slots it
  spawns.
- **EntrySlot k**: f1 = k. Entry 0 = effect start; named entries point at a spawner's Signal and
  carry the spawner's name ("Root").
- CLayerCompileCache fields a writer sets: f0 constants, f1 range records, f2 fields, f3 attribute
  records, f5 emitted events, f7 samplers, f8 renderers, f9 scripts, f11 incoming payload event,
  f16 kind mask, f20 name; f21 = 1 when it emits `__e_Child`; f15 = f25 = 1 on layers without an
  EventStream sampler; f17/f18/f19 per-script requirement masks; constants f24 = 14,
  f27 = f28 = -1.0, f30 = 0.2, f31 = 10. Unknown: f12, f13, f14.
- Sampler f3 = kind (3 curve, 4 event stream, 5 shape, 9 turbulence); Event f3 = payload bytes.

## 5. Platforms

- 2,205 files have all four copies (PC, Switch, PS4, PS5 in that order); `rmagan/lightning_projectile`
  has no graph (unfinished), so **no game file is PC-only**.
- Console graphs reuse the PC copy's entry and event slot objects (6,615/6,615); their layer slots
  point at their own layer copies or at an earlier copy's layers.
- CParticleEffect f1 lists the graphs in file order. A PC-only file passes validate(); whether the
  game accepts it is a GUESS.

## 6. Remapping (transplant)

- Object-number fields: CParticleEffect f1, f3; CParticleAttributeList f0; CLayerGraphCompileCache
  f2, f3, f4; LayerSlot f0; CLayerCompileCache f2, f3, f5, f7, f8, f9, f11; CLayerCompileCacheEvent
  f2; Renderer f1, f2; Sampler f1. Every object is reachable from #1 through these alone (except
  editor pin objects and 6 files with undecoded objects).
- Indices to keep consistent: slot indices in Layer/Event/EntrySlots; ParticleInput f1; Field f4,
  f5; script digit externals and their f4 records.
- String-index fields: every object's class; Script f0, f5 (-1 none), f6; Layer f20; Attrib f0;
  Event f0; Payload f0; Renderer f4; Input f2; Property f0, f3; Sampler f0; Graph f0; EntrySlot f0;
  EventSlot f0; AttributeDeclaration f0; Pin f0, f10. Localised text (count, then "eng" tag +
  string): AttributeDeclaration f2, f3; Curve f0; Turbulence f0.
- String table order: class names first, then strings by first use walking objects in file order.
  VERIFIED 2,166/2,200 decodable files.

## Proof (strategy A: empty skeleton + transplanted layers)

Skeleton `fx_catacombs_dustmotes_10x10`; Root from `presets/effects/basic`; billboard+light layer
and its "Fade" attribute from `fx_horadric_light`; graph generated; everything renumbered; string
and class tables rebuilt; consoles deep-copied. 62,151 bytes, 579 objects; `check` and
`roundtrip --check` clean; lift/lower reproduces all three inputs byte for byte; PC copy matches the
stock horadric light object for object (146/146). Rebuilding every stock file's PC copy this way
reproduces 1,490 of 1,491 eligible files (656 with shared layers skipped).

## Still missing / unknown

- Moving a layer under another parent (its incoming payload must match what the parent sends);
  layers shared by several slots; adding fields or externals to a transplanted script.
- Built-in field 3; script kinds 1-3 and why 4 and 5 both exist; field f3 bits 8/16/32; layer f12,
  f13, f14; Attrib f4; Event f1; renderer f3 (a hash); whether event-slot order or console copies
  matter to the game. Nothing here has been run in the game.
- Strategy B (layers from nothing): best as parametrised layer templates built on A; new VM
  programs would need new function descriptors and externals, which nothing generates yet.
