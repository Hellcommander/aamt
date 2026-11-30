// Skill modifiers for skill-page mods: Diablo IV (Lord of Hatred) branches and Soulash 2 amplifier
// sockets, through the SkillModifiers D2RLoader plugin 0.7.0 (<game>\mods\SkillModifiers, LOH_PLAN.md);
// 0.8.0+ picks them by a right-click on the skill (RIGHTCLICK_PLAN.md), so by default no nodes.
// Canonical copy: ModifierSets.py pastes this block into each mod's mod.js (D2RMM mods cannot share
// code). The mod keeps its content and how a modifier changes its skill (calcs, variant rows); this
// block makes the rows, nodes, tooltips, page cells and the plugin's tables.
//
//   const MS = modifierSets({ label, cls, prefix, str, unlock, nodes })
//     label   the mod's name for messages     cls    charclass ('dru')
//     prefix  name prefix of the hidden rows  str    string key prefix ('WSMod')
//     unlock  hard points each branch needs, default [1, 3, 6]; names default Minor I / Minor II / Major
//     nodes   false (default, SkillModifiers 0.8.0+): no branch nodes on the pages; the player
//             right-clicks a skill and picks in the plugin's picker. true: the 0.7.0 page nodes.
//   The Diablo IV (Lord of Hatred) path from a skill: a Minor pair, a second Minor pair, then three
//   Majors at the tip; one pick from each, each opening after the one before.
//   MS.normalize(sets)    -> the sets, each with .mods (every option, flat) and .branches
//     a set: { skill, key, branches: { I: [2 Minors], II: [2 Minors], III: [3 Majors] } }
//     or the older { skill, key, mods: [enhanced, a, b] }: Enhanced becomes a Minor I option, a and
//     b two Majors (their row names stay `<prefix> <key> e|a|b`, so characters keep their picks).
//     A branch with no options is left out; the next one then opens after the one before it.
//     An option: { name (<= 47), short (<= 159), ... } plus whatever the mod reads itself
//     (calc, stats, hit, variant). Mode: `variant` -> 2 (row `<name> do`), `hit` -> 3 (row
//     `<name> hit`), else 0; or `mode` / `variantRow` set by the mod.
//   MS.skillRows(skills, sets, blank)        hidden option rows (no class) and the branch nodes (class rows)
//   MS.descRows(skilldesc, sets, placed, trees, blankDesc)
//     placed: skill name -> { SkillRow, SkillColumn, IconCel } (placeOnTree); trees: tree key ->
//     { page, parent }; each set names its tree in set.tree. Nodes go under the tree, one row per
//     skill in tree order (row 7 on), columns 1-3 = branches I-III. Returns page -> last row used.
//   MS.strings(addString, sets)              node and option names and tooltips
//   MS.tables(dir, skills, sets, gameRow)    modifiers.txt (appended), branches.txt, combos.txt, effects.txt
//                                           (written only with rows: a header-only table stops the game)
//     set.combos: [{ a, b, variantRow }] (option names; the row both run as when both are on).
//     set.fx: [{ modifier, skill, effect, variant, value, per, max, chance, radius, monster,
//     monsters, life }] with modifier / skill / variant as skills.txt row names (effects.txt of the
//     plugin: 1 after, 2 replace, 3 hit, 4 level, 5 stack).
function modifierSets(cfg) {
  const label = cfg.label;
  const unlock = cfg.unlock || [1, 3, 6];
  const names = cfg.branchNames || ['Minor I', 'Minor II', 'Major'];
  const MAX = { I: 2, II: 2, III: 3 };
  const KEYS = ['I', 'II', 'III'];
  const IDS = { I: ['e', 'f'], II: ['g', 'h'], III: ['a', 'b', 'c'] };
  const TABLE_DIR = 'd2rloader\\skillmodifiers\\';
  const COLS = {
    modifiers: ['skill', 'modifier', 'group', 'minpoints', 'mode', 'variant', 'name', 'desc'],
    branches: ['skill', 'group', 'after', 'node', 'name'],
    combos: ['skill', 'a', 'b', 'variant'],
    effects: ['modifier', 'skill', 'effect', 'variant', 'value', 'per', 'max', 'chance', 'radius', 'monster', 'monsters', 'life'],
  };
  const plain = (text) => /^[\x20-\x7E]*$/.test(text) && text.indexOf("'") < 0;

  function normalize(sets) {
    return sets.map((set) => {
      const given = set.branches || { I: set.mods ? [set.mods[0]] : [], II: [], III: set.mods ? set.mods.slice(1) : [] };
      const branches = [];
      const mods = [];
      KEYS.forEach((k, bi) => {
        const opts = given[k] || [];
        if (!opts.length) return;
        if (opts.length > MAX[k]) throw new Error(`${label}: ${set.skill} branch ${k} has ${opts.length} options (at most ${MAX[k]})`);
        if (bi > 0 && !branches.length) throw new Error(`${label}: ${set.skill} has branch ${k} without branch I`);
        const branch = { k, n: bi + 1, group: bi + 1, after: branches.length ? branches[branches.length - 1].group : 0, name: names[bi], mods: [] };
        opts.forEach((o, i) => {
          if (!o.name || o.name.length > 47 || (o.short || '').length > 159) throw new Error(`${label}: ${o.name || set.skill}: name 1-47 and short text <= 159 characters (the plugin's box)`);
          if (!plain(o.name + (o.short || ''))) throw new Error(`${label}: ${o.name}: only plain ASCII without apostrophes`);
          const id = IDS[k][i];
          const m = Object.assign({}, o, {
            id, branch: k, group: branch.group, minpoints: o.minpoints || unlock[bi],
            skillName: `${cfg.prefix} ${set.key} ${id}`, desc: `${cfg.prefix} ${set.key} ${id}`, str: `${cfg.str}${set.key}${id}`,
          });
          branch.mods.push(m);
          mods.push(m);
        });
        branch.node = `${cfg.prefix} ${set.key} n${branch.n}`;
        branch.str = `${cfg.str}${set.key}n${branch.n}`;
        branches.push(branch);
      });
      return Object.assign({}, set, { mods, branches });
    });
  }

  // Hidden option rows (class rows of one level the plugin gives and takes) and branch nodes
  // (class rows the plugin turns into "cycle this branch"; never learned). `blank()` -> an empty row
  // with the mod's plumbing columns (InGame, HitShift, *eol).
  function skillRows(skills, sets, blank) {
    const add = (name, extra) => {
      if (skills.rows.some((r) => String(r.skill).toLowerCase() === name.toLowerCase())) throw new Error(`${label}: a skill named "${name}" already exists`);
      const h = blank();
      Object.assign(h, {
        skill: name, charclass: cfg.cls, skilldesc: name, maxlvl: '1', reqlevel: '1', leftskill: '0', rightskill: '0',
        range: 'none', anim: 'SC', seqtrans: 'SC', monanim: 'xx',
      }, extra || {});
      Object.keys(h).forEach((c) => {
        if (!skills.headers.includes(c)) delete h[c];
      });
      h['*Id'] = String(skills.rows.length);
      skills.rows.push(h);
    };
    sets.forEach((set) => {
      // Options: no class and no description (no stock class skill is off a tree, and an option
      // has no cell); the plugin gives and takes them, its box and the node tooltip name them.
      set.mods.forEach((m) => add(m.skillName, { charclass: '', skilldesc: '' }));
      if (cfg.nodes) set.branches.forEach((b) => add(b.node, { passive: '1' }));
    });
  }

  // The branch nodes get cells under their tree. `blankDesc()` -> an empty skilldesc row.
  function descRows(skilldesc, sets, placed, trees, blankDesc) {
    if (!cfg.nodes) return {}; // right-click picker: nothing on the pages
    const taken = {};
    skilldesc.rows.forEach((d) => {
      if (Number(d.SkillPage) > 0) taken[`${d.SkillPage}/${d.SkillRow}/${d.SkillColumn}`] = d.skilldesc;
    });
    const lastRow = {};
    const desc = (name, fields) => {
      const row = blankDesc();
      Object.assign(row, { skilldesc: name }, fields);
      skilldesc.rows.push(row);
    };
    const byTree = {};
    sets.forEach((set) => (byTree[set.tree] = byTree[set.tree] || []).push(set));
    Object.keys(byTree).forEach((tk) => {
      const tree = trees[tk];
      const cellKey = (set) => Number(placed[set.skill].SkillRow) * 200 + Number(placed[set.skill].SkillColumn);
      byTree[tk].slice().sort((a, b) => cellKey(a) - cellKey(b)).forEach((set, n) => {
        const row = 7 + n;
        const cell = placed[set.skill];
        set.branches.forEach((b) => {
          const key = `${tree.page}/${row}/${b.n}`;
          if (taken[key]) throw new Error(`${label}: the ${b.name} node of ${set.skill} and ${taken[key]} share page ${tree.page} row ${row} column ${b.n}`);
          taken[key] = b.node;
          desc(b.node, {
            SkillPage: String(tree.page), SkillRow: String(row), SkillColumn: String(b.n), ListRow: String(tree.parent), IconCel: cell.IconCel,
            'str name': `${b.str}Name`, 'str short': `${b.str}Long`, 'str long': `${b.str}Long`, 'str alt': `${b.str}Name`,
          });
        });
        lastRow[tree.page] = Math.max(lastRow[tree.page] || 0, row);
      });
    });
    return lastRow;
  }

  const wrap = (text, width) => {
    const lines = [];
    let line = '';
    String(text).split(' ').forEach((w) => {
      if (line && line.length + 1 + w.length > width) {
        lines.push(line);
        line = w;
      } else {
        line = line ? `${line} ${w}` : w;
      }
    });
    if (line) lines.push(line);
    return lines.join('\n');
  };

  function strings(addString, sets) {
    const keys = ['Alt+click', 'Alt+Shift+click', 'Alt+Ctrl+click'];
    if (!cfg.nodes) return; // the picker names options from modifiers.txt (name, desc)
    sets.forEach((set) => {
      set.branches.forEach((b, bi) => {
        const before = bi > 0 ? set.branches[bi - 1].name : '';
        addString(`${b.str}Name`, `${set.skill}: ${b.name}`);
        const opts = b.mods.map((m) => `${m.name}:\n${wrap(m.short || '', 40)}`).join('\n\n');
        addString(`${b.str}Long`, `${b.name} of ${set.skill}, free: one of\n${opts}\n\nNeeds ${b.mods[0].minpoints} points in ${set.skill}${before ? `\nand a ${before} pick` : ''}.\nClick to switch, or ${keys[bi]} ${set.skill}.`);
      });
    });
  }

  const append = (path, cols, rows, always) => {
    if (!rows.length && !always) return;
    let text;
    try {
      text = D2RMM.readTxt(path).replace(/\r/g, '');
    } catch (e) {
      text = '';
    }
    if (!rows.length && !text.trim()) return;
    if (!text.trim()) text = `${cols.join('\t')}\n`;
    if (text.split('\n')[0] !== cols.join('\t')) throw new Error(`${label}: ${path} has another header (written for another version of the plugin)`);
    if (!text.endsWith('\n')) text += '\n';
    rows.forEach((r) => {
      text += `${cols.map((c) => String(r[c] === undefined ? 0 : r[c])).join('\t')}\n`;
    });
    D2RMM.writeTxt(path, text);
  };

  // `gameRow(skills, 'skill', name)` -> the row number as the game counts it.
  function tables(dir, skills, sets, gameRow) {
    const mods = [];
    const branches = [];
    const combos = [];
    sets.forEach((set) => {
      const skill = gameRow(skills, 'skill', set.skill);
      set.mods.forEach((m) => {
        const mode = m.mode !== undefined ? m.mode : m.variant ? 2 : m.hit ? 3 : 0;
        const vname = m.variantRow || (m.variant ? `${m.skillName} do` : m.hit ? `${m.skillName} hit` : '');
        mods.push({
          skill, modifier: gameRow(skills, 'skill', m.skillName), group: m.group, minpoints: m.minpoints, mode,
          variant: vname ? gameRow(skills, 'skill', vname) : 0, name: m.name, desc: m.short || '',
        });
      });
      set.branches.forEach((b) => branches.push({ skill, group: b.group, after: b.after, node: cfg.nodes ? gameRow(skills, 'skill', b.node) : 0, name: b.name }));
      (set.combos || []).forEach((c) => {
        const id = (optName) => {
          const m = set.mods.find((x) => x.name === optName);
          if (!m) throw new Error(`${label}: ${set.skill} combo names ${optName}, which is not one of its options`);
          return gameRow(skills, 'skill', m.skillName);
        };
        combos.push({ skill, a: id(c.a), b: id(c.b), variant: gameRow(skills, 'skill', c.variantRow) });
      });
    });
    append(`${dir}${TABLE_DIR}modifiers.txt`, COLS.modifiers, mods);
    append(`${dir}${TABLE_DIR}branches.txt`, COLS.branches, branches);
    append(`${dir}${TABLE_DIR}combos.txt`, COLS.combos, combos);
    // Effects of the options on casts (effects.txt): set.fx rows name their rows; numbers as given.
    const effects = [];
    sets.forEach((set) => (set.fx || []).forEach((f) => {
      effects.push(Object.assign({}, f, {
        modifier: gameRow(skills, 'skill', f.modifier), skill: gameRow(skills, 'skill', f.skill),
        variant: f.variant ? gameRow(skills, 'skill', f.variant) : 0,
      }));
    }));
    append(`${dir}${TABLE_DIR}effects.txt`, COLS.effects, effects);
  }

  return { normalize, skillRows, descRows, strings, tables, unlock, names };
}
