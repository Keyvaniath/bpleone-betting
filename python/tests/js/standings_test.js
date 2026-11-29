// (2026-11-29) node test for js/standings.js grouping and ranking: run by python/tests/test_odds_integrity.py
const assert = require("assert");
global.window = {};
require("../../../js/standings.js");
const { _groups: groups, _sort: sort } = window.EdgeStandings;
const e = (abbr, stats) => ({ team: { abbreviation: abbr, shortDisplayName: abbr }, stats: Object.entries(stats).map(([name, value]) => ({ name, value, displayValue: String(value) })) });
const tree = { name: "NHL", children: [{ name: "Eastern Conference", children: [
  { name: "Atlantic Division", standings: { entries: [e("OTT", { points: 37, gamesPlayed: 28, wins: 17 }), e("BOS", { points: 37, gamesPlayed: 26, wins: 16 }), e("TOR", { points: 40, gamesPlayed: 29, wins: 18 })] } },
  { name: "Empty", standings: { entries: [] } }] }] };
const gs = groups(tree);
assert.strictEqual(gs.length, 1);
assert.strictEqual(gs[0].name, "Atlantic Division"); assert.strictEqual(gs[0].parent, "Eastern Conference");
// NHL: points first, then FEWER games played (BOS over OTT at 37 points)
assert.deepStrictEqual(gs[0].entries.slice().sort(sort("NHL")).map((x) => x.abbr), ["TOR", "BOS", "OTT"]);
// NFL / NBA: win percentage first
const nfl = groups({ standings: { entries: [e("A", { winPercent: 0.7, wins: 7, pointDifferential: 10 }), e("B", { winPercent: 0.9, wins: 9, pointDifferential: 5 }), e("C", { winPercent: 0.7, wins: 7, pointDifferential: 40 })] } });
assert.deepStrictEqual(nfl[0].entries.slice().sort(sort("NFL")).map((x) => x.abbr), ["B", "C", "A"]);
console.log("standings ok");
