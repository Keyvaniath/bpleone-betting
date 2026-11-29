// (2026-11-29) node test for js/leaders.js pace arithmetic: run by python/tests/test_odds_integrity.py
const assert = require("assert");
global.window = {};
require("../../../js/leaders.js");
const { _pace: pace, _gamesPlayed: gp } = window.EdgeLeaders;
// 62 points in 28 team games over an 82-game season
assert.strictEqual(pace(62, 28, 82), 182);
assert.strictEqual(pace(3340, 11, 17), 5162);
// no pace when it cannot be computed: no games, a finished season, a zero or negative total
assert.strictEqual(pace(62, 0, 82), null);
assert.strictEqual(pace(62, undefined, 82), null);
assert.strictEqual(pace(62, 82, 82), null);
assert.strictEqual(pace(0, 10, 82), null);
assert.strictEqual(pace(-5, 10, 82), null);
// games played from a nested standings tree; W + L + OTL when gamesPlayed is absent
const tree = { children: [{ standings: { entries: [{ team: { abbreviation: "EDM" }, stats: [{ name: "gamesPlayed", value: 28 }] }] },
                           children: [{ standings: { entries: [{ team: { abbreviation: "DAL" }, stats: [{ name: "wins", value: 8 }, { name: "losses", value: 3 }, { name: "ties", value: 0 }] },
                                                               { team: {}, stats: [{ name: "gamesPlayed", value: 9 }] }] } }] }] };
assert.deepStrictEqual(gp(tree), { EDM: 28, DAL: 11 });
console.log("leaders ok");
