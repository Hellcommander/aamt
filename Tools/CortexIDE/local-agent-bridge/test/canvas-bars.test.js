"use strict";

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const { test, EXT } = require("./harness");

const window = { React: {
  createContext: value => value,
  useContext: value => value,
  createElement: (type, props, ...children) => ({ type, props, children }),
} };
vm.runInNewContext(fs.readFileSync(path.join(EXT, "media", "canvas-runtime.js"), "utf8"), { window });

for (const horizontal of [true, false]) {
  test("bar chart keeps both datasets and shares their scale, horizontal=" + horizontal, () => {
    const root = window.CanvasRuntime.BarChart({
      categories: ["A", "B"], horizontal, showValues: true,
      series: [{ name: "Early", data: [2, 1] }, { label: "Late", data: [4, 8] }],
    });
    const rows = root.children[0];
    assert.strictEqual(rows.length, 4);
    const bars = Array.from(rows, row => horizontal ? row.children[1].children[0] : row.children[1]);
    assert.deepStrictEqual(bars.map(bar => bar.props.style[horizontal ? "width" : "height"]),
      ["25%", "50%", "12.5%", "100%"]);
    assert.notStrictEqual(bars[0].props.style.background, bars[1].props.style.background);
    assert.ok(JSON.stringify(rows[1]).includes("Late"));
  });
}
