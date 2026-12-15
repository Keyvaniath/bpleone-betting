// (2026-11-29) node test for js/book.js row planning: run by python/tests/test_odds_integrity.py
const assert = require("assert");
global.window = {};
global.document = { hidden: false };
require("../../../js/book.js");
const plan = window.EdgeBook._plan;
const g = (sport, id, date, extra) => Object.assign({ sport, id, date, start: date + "T18:00Z", matchup: id, away: "A", home: "H" }, extra || {});
const B = { date_et: "2026-11-29", games: [
  g("NFL", "n1", "2026-11-29", { grade: "B", pick: { team: "H", book_american: -150 } }), g("NFL", "n2", "2026-11-29"), g("NFL", "n3", "2026-12-03"),
  g("NBA", "b1", "2026-11-29"), g("NHL", "h1", "2026-11-30"), g("NCAAF", "c1", "2026-12-04", { college: true }) ],
  results: { open: [{ sport: "NFL", matchup: "n2", date: "2026-11-29", team: "A", book_american: 200, grade: "B" },
                    { sport: "NFL", matchup: "n1", date: "2026-11-29", team: "H", book_american: -150, grade: "B" }] } };

// before kickoff: ALL = the majors, today only; college has its own tab; counts are today's
let P = plan(B, {}, "ALL");
assert.deepStrictEqual(P.days, ["2026-11-29"]);
assert.deepStrictEqual(P.rows.filter((r) => r.date === "2026-11-29").map((r) => r.id).sort(), ["b1", "n1", "n2"]);
assert.deepStrictEqual(P.tabs, ["ALL", "NFL", "NBA", "NHL", "NCAAF"]);
assert.strictEqual(P.count("NFL"), 2); assert.strictEqual(P.count("NHL"), 0); assert.strictEqual(P.nextDay("NHL"), "11/30");
assert.strictEqual(P.nextDay("NCAAF"), "12/4");
// an open bet at a different price than the listed pick is attached; the pick's own log is not repeated
assert.strictEqual(P.rows.find((r) => r.id === "n2").open_bets.length, 1);
assert.strictEqual(P.rows.find((r) => r.id === "n1").open_bets.length, 0);

// a sport tab shows every upcoming day of that sport
P = plan(B, {}, "NFL");
assert.deepStrictEqual(P.days, ["2026-11-29", "2026-12-03"]);

// kickoff: n1 has started on the scoreboard while the board file still lists it pre-game ->
// the live row replaces it (one row, started, no pre-game prices), and the count does not double
const live = { NFL: [Object.assign(g("NFL", "n1", "2026-11-29"), { started: true, as: "7", hs: "3", state: "in" }),
                     Object.assign(g("NFL", "n9", "2026-11-29"), { started: true, done: true, state: "post" }),
                     Object.assign(g("NFL", "n2", "2026-11-29"), { started: false, state: "pre" })] };
P = plan(B, live, "ALL");
const n1 = P.rows.filter((r) => r.id === "n1");
assert.strictEqual(n1.length, 1); assert.strictEqual(n1[0].started, true); assert.strictEqual(n1[0].pick, undefined);
assert.ok(P.rows.some((r) => r.id === "n9" && r.started));           // a final the board no longer lists still shows
assert.ok(P.rows.some((r) => r.id === "n2" && !r.started));          // not started: still the board's priced row
assert.strictEqual(P.count("NFL"), 3);

// the summary count is what the table shows: started games stay in today's count, and a bet on a started
// game still counts (the board file alone would say 1 game / 0 bets here)
const dayCount = window.EdgeBook._dayCount;
assert.deepStrictEqual(dayCount(B, {}, []), { day: "2026-11-29", games: 3, bets: 1 });
assert.deepStrictEqual(dayCount(B, live, [{ sport: "NFL", matchup: "n1", team: "H" }]), { day: "2026-11-29", games: 4, bets: 1 });
assert.deepStrictEqual(dayCount(B, live, []), { day: "2026-11-29", games: 4, bets: 0 });
// (2026-12-15) leans are info only: with bet_grades A/B, a C pick on the board is not counted as a bet
const BL = Object.assign({}, B, { bet_grades: ["A", "B"], games: B.games.map((x) => x.id === "n1" ? Object.assign({}, x, { grade: "C" }) : x) });
assert.deepStrictEqual(dayCount(BL, {}, []), { day: "2026-11-29", games: 3, bets: 0 });

// a game on today's scoreboard that DraftKings has not priced: listed as off the board (no prices, no pick),
// counted once, and it never appears twice once the board file picks it up
const live2 = { NBA: [Object.assign(g("NBA", "b1", "2026-11-29"), { started: false, state: "pre" }),
                      Object.assign(g("NBA", "b7", "2026-11-29"), { started: false, state: "pre" })] };
P = plan(B, live2, "NBA");
const b7 = P.rows.filter((r) => r.id === "b7");
assert.strictEqual(b7.length, 1); assert.strictEqual(b7[0].noline, true); assert.strictEqual(b7[0].pick, undefined); assert.strictEqual(b7[0].odds, undefined);
assert.strictEqual(P.rows.filter((r) => r.id === "b1").length, 1); assert.strictEqual(P.rows.find((r) => r.id === "b1").noline, undefined);
assert.strictEqual(P.count("NBA"), 2);
assert.ok(plan(B, live2, "ALL").rows.some((r) => r.id === "b7" && r.noline));
assert.ok(!plan(B, live2, "NFL").rows.some((r) => r.id === "b7"));
// tomorrow's unpriced game is not invented from a stale scoreboard day
assert.ok(!plan(B, { NBA: [Object.assign(g("NBA", "b8", "2026-11-28"), { started: false })] }, "NBA").rows.some((r) => r.id === "b8"));

// nothing today for the majors: ALL falls forward to the next day with games
const B2 = { date_et: "2026-11-28", games: [g("NHL", "h1", "2026-11-30"), g("NFL", "n3", "2026-12-03")] };
assert.deepStrictEqual(plan(B2, {}, "ALL").days, ["2026-11-30"]);
console.log("book ok");
