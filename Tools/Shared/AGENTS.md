# Shared AI asset pipeline — agent handoff

Working directory for this toolkit stage:

```
D:\games\Ai assisted toolkit\Tools\Shared
```

Read [AI_ASSET_RESOURCES.md](AI_ASSET_RESOURCES.md) before generating any image,
mesh, material, DDS, or audio. Probe the machine; do not assume servers are up:

```powershell
python ai_resources.py
python ai_resources.py --ensure image
python ai_resources.py --json
```

## Image pixels (Stable Diffusion 3.5)

SD3.5 on **:1338** is the image stage. Agents must use it for game icons,
sprites, tilesheets, and concept refs.

- Client: `sd_http_client.py` (`detect_server`, `generate_image`, `plan_sd_size`)
- Lifecycle: `sd_server_lifecycle.py` (`ensure_sd_server`, `managed_sd_server`)
- Server source: `sd35_server.py` (copied to `E:\tools\sd3.5\sd3.5\server.py` on start)
- Auth: the machine's existing `hf auth login` (`hf_token_switch.use_media_token()` just confirms it; no token names live in the repo)
- Start: `Tools\Start-StableDiffusionServer.ps1`  Stop: `Stop-StableDiffusionServer.ps1`

Do **not**:

- Use Cursor's image generator for game tiles or to "fix" a bad SD run
- POST to `/` or a guessed `/generate`-only URL without `/v1/images/generations`
- Stand up a second SD process on another port
- Generate native 32×32 with SD3.5 (near-black). Plan at 512 (`kind="icon"`), downscale
- Point `HF_HOME` at a drive that hides `%USERPROFILE%\.cache\huggingface\stored_tokens`

Do:

- `ensure("image")` then `make_image(...)` for one-off refs
- Game CLIs that already wrap `managed_sd_server` (Soulash 2 `generate-icons`)
- `AAMT_SD_KEEP_SERVER=1` for a batch of CLI invocations
- Prefer txt2img for new silhouettes; img2img is `image` + `strength` on the server

`:1338` must be **aamt-1338** (`Shared/sd35_server.py`). Starfield SFMAG
`sd_server.py` often steals that port; `ensure("image")` and
`Start-StableDiffusionServer.ps1` replace a foreign listener. Do not talk to it.

Soulash 2 skill icons: `Tools\Soulash2\SkillCreator` — `generate-icons --id <id> --overwrite`.
128px atlas cells, index 0 bottom-left. `--names` is comma-separated **display names**.

## Other stages

| Stage | Module | Port / kind |
|---|---|---|
| mesh | `trellis_http_client.py` | :7960 FP16 + RAM offload; `--precision half`; stops after each job unless `AAMT_TRELLIS_KEEP_SERVER=1`. **The default mesh stage**: creatures, characters, anything with limbs, thin parts or detail that matters (it rebuilds real volume and backs) |
| fast mesh | `sf3d_client.py` (`ai_resources.make_fast_mesh` / `make_fast_meshes`) | Stable Fast 3D in its own venv (`AAMT_SF3D_HOME`, default `E:\tools\stable-fast-3d`); one model load per batch, seconds per mesh; stops SD/TRELLIS first (`AAMT_KEEP_SERVERS=1` to skip) and takes the GPU lock; cuts plain-white concepts itself. **Reserved for background props and simple compact objects** (crates, terminals, beacons, round drones): it guesses the back from one view, so backs come out pale and smooth, and thin limbs fuse into slabs. Use TRELLIS for everything else |
| animate | `anim_client.py` (`ai_resources.make_animated_mesh`) | UniRig rig + skin, Wan2.2-TI2V-5B clip per action rendered from the rigged mesh, CoTracker3 tracks -> fitted bone rotations -> skinned .glb. Venvs under `E:\tools\anim` (`AAMT_ANIM_HOME`), weights in `D:\hf-cache\local`. Hours per creature on this card; every stage cached in a work folder; read `preview.png` and `fit/<clip>.json` (`mean_px`) after. [ANIMATION.md](ANIMATION.md) |
| particles | `particle_client.py` (`ai_resources.make_particles`) | Description -> particle texture: SD3.5 key frame on black, Wan2.2-TI2V-5B clip of it moving, then `particles/fx_frames.py` cuts alpha (brightness, or BiRefNet cut-outs for solid debris), one shared crop, picked or looped frames -> flipbook atlas (frame 0 top-left) + `<name>_effect.json` emitter layer. Presets: explosion, impact, smoke_puff, electric, magic_burst, flame_loop, energy_orb, shards, glyph. Fetches Wan/BiRefNet weights and timm/kornia on first use. Read `<name>_preview.png` / `.gif` after. [PARTICLES.md](PARTICLES.md) |
| mesh fix | `mesh_edit.py` (`ai_resources.inspect_mesh` / `preview_mesh` / `edit_mesh`) | Post-generation repair loop: `info` (pieces, tris, texture hints) -> `preview` (4-view PNG to Read) -> `fix` op chain -> preview again. trimesh ops (drop-small, keep-largest, merge, cut, rotate, texture brightness/min-luma/saturation/tint, match-back for pale guessed backs; min-luma lifts the near-black albedo TRELLIS bakes for dark or metal concepts) plus headless Blender (newest under `D:\tools\Blender Foundation`, or `AAMT_BLENDER`) for `--remesh VOXEL` (fuses SF3D shards into one shell, rebakes texture) and `--decimate N`. Typical SF3D fix: `--remesh 0.008 --decimate 14000 --drop-small 0.02`; ~1 min with Blender |
| material | `material_maker_client.py` | CLI |
| pixels | `pixelorama_client.py` | Godot CLI + visible GUI; Magi-Tech: `Tools\Starbound\produce_pixelorama_sheets.py` |
| layering | `ucupaint_support.py` / `ucupaint_bake.py` | Blender add-on; bake real maps onto mesh UVs |
| compress | `tool_paths.texconv_exe` | CLI |
| audio | `audio_pipeline.py` / `audio_asset_library.py` | in-process SA3 + `D:\assets\audio` |

Do not use the Caves of Qud Space-Time Vortex generators, or `Common/bake_texture.py` procedural noise, for Transcendence skins.

One 11 GB GPU, ONE CUDA job at a time (two at once, or a job beside the game, has
crashed the driver and restarted the PC). Hold `gpu_hub.acquire_gpu` per request;
call `gpu_hub.hold_gpu_job` before starting a model server, loading in-process weights
(Stable Audio, refart) or even looking for a running server. Taking the job lease:
evicts servers an earlier job left on the card (SD, TRELLIS, registered ones; Ollama
only unloads), cools down 30 s after a dead holder, then waits until the card is clear
(no D2R/D2RLoader, no foreign python/ollama CUDA process, VRAM under
`AAMT_GPU_IDLE_MIB`=3500). A job that starts a server calls `register_server`; in-process
models call `register_unload`; both leave the card when the lease ends. Requests (and the
SD server at load) get a PyTorch VRAM cap worked out from FREE memory minus 768 MiB headroom
(`gpu_hub.vram_fraction`; about 80% with the desktop's 1.4-1.7 GB; `AAMT_GPU_VRAM_HEADROOM_MIB`,
`AAMT_GPU_VRAM_FRACTION`=<share> fixed / 0 off; SA3 keeps its own 0.6) so OOM is an error,
not a spill. A fixed share of total VRAM is wrong: 90% already reached past physical memory. `python Tools\Common\gpu_hub.py --status` shows lease, card and servers.

The game is a GPU job too (2026-11-26: D2R launched beside an SD job that held the lease, hard
reset). Never start D2R / D2RLoader by hand from a tool call: `Invoke-D2RBotTest.ps1` takes the
lease first (`gpu_hub.py --hold-for-game`, kept until the game closes) and does not start the game
when another job holds it, the card is busy, or Ollama has a model loaded. A job holding the lease
when the user starts the game stops its servers, unloads its models between requests and waits
until the game is closed. A script that puts a model on the card by itself (worker in its own venv)
wraps its run in `gpu_hub.gpu_job(label)`: no request lock, a no-op under a parent that holds the
lease (found by the parent chain even without `AAMT_GPU_JOB_OWNER`), its own lease when run alone.

## Audio (Stable Audio 3 + D:\assets\audio)

SFX belong on the `audio` stage. Agents retrieve from the purchased zip library,
then generate a variant — they do not invent a new commercial pack.

- Library: `audio_asset_library.py` (`ingest`, `search_text`, `search_audio`). Packs are zips or 7z archives anywhere
  under `D:\assets\audio` (a zip in a folder is named with it). License tiers: `own`, `direct` (Function Loops bt25,
  Tao & Sound: ship altered, no AI), `restricted` (`Omni/`, the Ovani packs: no AI, nothing standalone, used only where
  Noise Alchemy has no fitting sound), `reference` (Noise Alchemy, Dark Fantasy: AI references, transformed derivatives).
- Generate: `audio_pipeline.py` / `ai_resources.make_audio`
- Backend: `aamt_stable_audio_backend.py` (SA3 `init_audio` + GPU lock)
- Listen: `audio_listener.py` (`Listener.pick` / `compare` / `audit`): the CLAP judge, on CPU, picks takes and
  gates changes. Judge sound quality with it, never by ear or by running a game.
- Decide: `audio_agent.py` (`Agent.propose`): the local audio agent picks clips, lays out layers and tuning, renders
  seeds and lets the listener choose; `AudioBench.exe` / `AudioBench-GUI.bat` put all of this in a control-panel page.
- Rebuild: `audio_rebuild.py` (`rebuild(name, clips, n, purpose, listener, max_corr=...)`, or folder mode over
  .meta.json sidecars): a sound from licensed or barred-pack clips that stays far from every clip. Never ship a
  direct- or restricted-tier clip cleaned and levelled only; run it through this.
- Ship: `audio_seal.py`: seal a mod's sounds into one MTSA1 archive; Lua (`install-lua`) and C++ (fork
  `SealedAssetSource`, `write-cpp-key`) readers unseal in memory. One build key per game (`--game NAME`, in
  `%LOCALAPPDATA%\SealedAudio\game-keys`, never committed, no shared default); `rekey` moves an archive to another key.
  Other mods: their own key + `--embed-key` (sounds.key beside the archive); Chimera mods: wrapped keys via the loader's public key.
  Checking for leaked keys, key files or loose copies of sealed sounds: run `audio_seal.py audit <folders...>` ONCE
  (all folders in one call; seconds, a few lines of output, exit 1 on findings). Never walk folders, hash files or
  grep for key bytes by hand: every extra tool call re-sends the whole conversation and costs tokens on per-token
  billing. Leaked keys live in `%LOCALAPPDATA%\SealedAudio\retired`.
- Shape: `audio_bench.py`: mixing, blending, texture layering and effects (pitch, formant, EQ30, saturation,
  modulation, reverb, ...) as deterministic DSP from a recipe. An agent decides the recipe from `analyze()` and the
  listener; the bench applies it. No model touches audio. `AUDIO_BENCH.md` has the recipe format.
- First run: `python audio_pipeline.py ingest --fast`

Do **not** skip retrieval when the index has assets. Pass `archetype` when known
(`laser`, `ui`, `alien`, `mech`, `ship`, `magic`, `ambience`, `voice`, `impact`).

## Checks before you stop

1. `python ai_resources.py` shows the stage you used.
2. Image jobs went through `:1338`, not Cursor image gen.
3. You did not leave a second SD/TRELLIS server on a duplicate port.
4. Audio jobs went through `make_audio` / `audio_pipeline.py`, referencing `D:\assets\audio`.
