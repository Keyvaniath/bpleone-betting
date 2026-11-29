// (2026-11-29) node test for js/news.js tagging and filtering: run by python/tests/test_odds_integrity.py
const assert = require("assert");
global.window = {};
global.document = { readyState: "complete", querySelectorAll: () => [] };
require("../../../js/news.js");
const { _tagOf: tag, _dropped: drop } = window.EdgeNews;
const T = [
  ["Ducks' Cutter Gauthier scores 20th goal of month to tie NHL record", "record", false],
  ["The Connor McDavid Scoring Tracker: Can the Oilers' superstar break 200 points?", "record", false],
  ["Ovechkin scores 900th career goal", "record", false],
  ["Patriots star WR A.J. Brown placed on IR in latest setback", "injury", false],
  ["Flyers' Michkov out with illness, delaying return after benching", "injury", false],
  ["Maple Leafs' Chris Tanev injured in collision vs. Bruins, placed on IR", "injury", false],
  ["Wizards fire coach Brian Keefe after latest blowout loss", "move", false],
  ["Chiefs sign veteran kicker", "move", false],
  ["NHL Tonight: What to watch in Wild-Blackhawks, Canucks-Bruins", null, false],
  ["Fantasy football rankings for Week 12: Running back", null, true],
  ["Allstate Playoff Predictor", null, true],
  ["2026 college football SP+ rankings for all 138 FBS teams", null, true],
  ["2026 college football coaching carousel: Tracking every open job", null, true],
];
for (const [h, t, d] of T) {
  assert.strictEqual(drop(h), d, "drop: " + h);
  if (!d) assert.strictEqual(tag(h), t, "tag: " + h);
}
console.log("news ok");
