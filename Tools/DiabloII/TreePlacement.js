// Places the new skills of a skill-page mod on their parent tab's tree cells.
// Canonical copy: TreePlacement.py pastes this block into each skill-page mod's mod.js
// (D2RMM mods cannot share code), together with that mod's STOCK_CELLS table.
//
//   placeOnTree(skills, skilldesc, cls, list, stockCells, label)
//     skills, skilldesc  the tables as they are before the mod adds rows
//     cls                charclass of the page ('sor', 'bar', ...)
//     list               [{ name, slot, parent }]: the new skill, the stock skill whose cell it
//                        takes, and the parent tab's SkillPage ('1'-'3')
//     stockCells         slot name -> [page, row, column, reqlevel, IconCel, [prerequisites]] in
//                        the unmodded game
//   returns              name -> { SkillRow, SkillColumn, IconCel, reqlevel, reqskill1-3 }, the
//                        prerequisites already turned into the page's own new skills
//
// A new page shows its parent tab's picture, so each new skill takes a cell that picture frames.
// The class pictures the game ends up with keep the stock frames even when a total conversion
// moves skills in the tables (seen 2026-11-27: Reimagined moves Hunger to row 6, the icon theme
// installed after it brings back the stock Druid picture, framed at row 5), so the frames are
// the stock cells:
//   1. the slot's stock cell, with the slot skill's level and icon when it is still a class skill
//      (else the stock ones) and the stock prerequisites (they are the picture's arrows);
//   2. a slot without a stock cell on the parent tab: the slot skill's cell now, if free;
//   3. else a stock-framed cell of the parent tab no new skill has taken yet (row by row);
//   4. else any free cell, with the stock level and icon.
// Prerequisites that do not lead to a new skill of the same page are left out (with a warning).
function placeOnTree(skills, skilldesc, cls, list, stockCells, label) {
  const descs = {};
  skilldesc.rows.forEach((d) => {
    const k = String(d.skilldesc || '').toLowerCase();
    if (k && !descs[k]) descs[k] = d;
  });
  // Class skills on a tree cell, per page; first row of each name only (findRow does the same).
  const byName = {};
  skills.rows.forEach((r) => {
    const name = String(r.skill || '').toLowerCase();
    if (!name || byName[name] !== undefined) return;
    byName[name] = null;
    if (r.charclass !== cls) return;
    const d = descs[String(r.skilldesc || '').toLowerCase()];
    if (!d) return;
    const row = Number(d.SkillRow);
    const col = Number(d.SkillColumn);
    if (!(row >= 1 && row <= 6 && col >= 1 && col <= 3)) return;
    byName[name] = { skill: r, desc: d, page: String(d.SkillPage), row, col };
  });
  // The cells each parent tab's picture frames: the stock cells of the tab's stock skills.
  const framed = {};
  Object.keys(stockCells).forEach((k) => {
    const st = stockCells[k];
    (framed[String(st[0])] = framed[String(st[0])] || []).push([Number(st[1]), Number(st[2])]);
  });
  Object.keys(framed).forEach((p) => framed[p].sort((a, b) => a[0] - b[0] || a[1] - b[1]));

  const taken = {}; // page -> cell -> new skill name
  const placed = {}; // new skill name -> { o, row, col, how }
  const free = (page, row, col) => !(taken[page] && taken[page][`${row}/${col}`]);
  const stock = (s) => stockCells[s.slot] || null;
  const onTab = (s) => {
    const st = stock(s);
    return st && String(st[0]) === String(s.parent) ? st : null;
  };
  function put(s, row, col, how) {
    if (!free(s.parent, row, col)) throw new Error(`${label}: two skills share the cell of ${s.slot}`);
    (taken[s.parent] = taken[s.parent] || {})[`${row}/${col}`] = s.name;
    const o = byName[s.slot.toLowerCase()] || null;
    placed[s.name] = { o, row, col, how };
  }
  // 1. the slot's stock cell
  list.forEach((s) => {
    const st = onTab(s);
    if (st && free(s.parent, Number(st[1]), Number(st[2]))) put(s, Number(st[1]), Number(st[2]), 1);
  });
  // 2. no stock cell on this tab: where the slot skill sits now
  list.forEach((s) => {
    if (placed[s.name] || onTab(s)) return;
    const o = byName[s.slot.toLowerCase()];
    if (o && o.page === String(s.parent) && free(s.parent, o.row, o.col)) put(s, o.row, o.col, 2);
  });
  // 3. a framed cell of the tab no new skill has taken, row by row
  list.forEach((s) => {
    if (placed[s.name]) return;
    const cell = (framed[String(s.parent)] || []).find(([r, c]) => free(s.parent, r, c));
    if (cell) put(s, cell[0], cell[1], 3);
  });
  // 4. any free cell
  list.forEach((s) => {
    if (placed[s.name]) return;
    for (let r = 1; r <= 6 && !placed[s.name]; r++) {
      for (let c = 1; c <= 3 && !placed[s.name]; c++) {
        if (free(s.parent, r, c)) put(s, r, c, 4);
      }
    }
    if (!placed[s.name]) throw new Error(`${label}: no free cell left for ${s.name}`);
  });

  // Level and icon of the slot skill (or the stock ones); the stock prerequisites.
  const pageOf = {};
  list.forEach((s) => (pageOf[s.name] = String(s.parent)));
  const out = {};
  list.forEach((s) => {
    const p = placed[s.name];
    const st = stock(s);
    const o = p.o && p.o.page === String(s.parent) ? p.o : null;
    const res = {
      SkillRow: String(p.row),
      SkillColumn: String(p.col),
      IconCel: o ? o.desc.IconCel : st ? String(st[4]) : '0',
      reqlevel: o ? o.skill.reqlevel : st ? String(st[3]) : '1',
    };
    const needs = st
      ? st[5].concat(['', '', '']).slice(0, 3)
      : p.o ? ['reqskill1', 'reqskill2', 'reqskill3'].map((c) => p.o.skill[c] || '') : ['', '', ''];
    needs.forEach((need, i) => {
      let mapped = '';
      if (need) {
        const n = list.find((x) => x.slot.toLowerCase() === need.toLowerCase() && pageOf[x.name] === pageOf[s.name]);
        mapped = n ? n.name : '';
        if (!mapped) console.warn(`${label}: ${s.name} drops its prerequisite ${need} (no new skill of the page takes its cell)`);
      }
      res[`reqskill${i + 1}`] = mapped;
    });
    if (p.how > 1) {
      const why = ['', '', 'where the slot skill sits now', 'a framed cell left over', 'a free cell'][p.how];
      console.warn(`${label}: ${s.slot} has no stock cell for this tab in STOCK_CELLS (or it is taken); ${s.name} takes ${why}: row ${p.row}, column ${p.col}`);
    }
    out[s.name] = res;
  });
  return out;
}
