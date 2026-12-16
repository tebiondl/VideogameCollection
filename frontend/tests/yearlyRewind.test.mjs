import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';

function load(source, dependencies = {}, globals = {}) {
  const code = ts.transpileModule(readFileSync(new URL(source, import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const exports = {};
  vm.runInNewContext(code, { exports, require: name => dependencies[name], ...globals });
  return exports;
}

const ownedCopies = load('../src/lib/ownedCopies.ts');
const stats = load('../src/lib/videogameStats.ts', { './ownedCopies': ownedCopies });
const completionDate = load('../src/lib/completionDate.ts');
const rewind = load('../src/lib/yearlyRewind.ts', { './ownedCopies': ownedCopies, './videogameStats': stats, './completionDate': completionDate });

const NOW = new Date('2026-11-13');
const build = (games, year = 2026, options = {}) => rewind.buildYearlyRewind(games, year, { now: NOW, ...options });
const names = entries => Array.from(entries, entry => (entry.game || entry).name);
const plain = value => JSON.parse(JSON.stringify(value));

test('completion dates are read as a year with an optional month', () => {
  assert.equal(rewind.rewindDateYear('2026'), 2026);
  assert.equal(rewind.rewindDateYear('2026-03-10'), 2026);
  assert.equal(rewind.rewindDateYear('20260310'), null);
  assert.equal(rewind.rewindDateYear('0000'), null);
  assert.equal(rewind.rewindDateYear(''), null);
  assert.equal(rewind.rewindDateMonth('2026'), null);
  assert.equal(rewind.rewindDateMonth('2026-3'), 2);
  assert.equal(rewind.rewindDateMonth('2026-13'), null);
});

test('only finished and viewed games have a completion date', () => {
  assert.equal(completionDate.effectiveCompletionDate({ status: 'Finished', completion_date: '2026-03' }), '2026-03');
  assert.equal(completionDate.effectiveCompletionDate({ status: 'Viewed', completion_date: '2026' }), '2026');
  for (const status of ['Not Started', 'Playing', 'Stopped', 'Infinite', null]) {
    assert.equal(completionDate.effectiveCompletionDate({ status, completion_date: '2026' }), null);
  }
  assert.equal(completionDate.effectiveCompletionDate({ status: 'Finished', completion_date: '' }), null);
});

test('stopped games use the day they were last stopped', () => {
  assert.equal(completionDate.effectiveStoppedDate({ status: 'Stopped', stopped_date: '2026-04-02' }), '2026-04-02');
  assert.equal(completionDate.effectiveStoppedDate({ status: 'Playing', stopped_date: '2026-04-02' }), null);
  const now = new Date(2026, 10, 5);
  assert.equal(completionDate.withStatus({ status: 'Playing', stopped_date: '2020' }, 'Stopped', now).stopped_date, '2026-11-05');
  // Already stopped, or switching to anything else, leaves the logged day alone.
  assert.equal(completionDate.withStatus({ status: 'Stopped', stopped_date: '2020' }, 'Stopped', now).stopped_date, '2020');
  assert.equal(completionDate.withStatus({ status: 'Stopped', stopped_date: '2020' }, 'Playing', now).stopped_date, '2020');
});

test('selecting Infinite defaults to the local year once and preserves a chosen year', () => {
  const now = new Date(2026, 0, 1, 0, 1);
  const game = { id: 1, name: 'Isaac', status: 'Playing', completion_date: '2013' };
  const infinite = completionDate.withStatus(game, 'Infinite', now);
  assert.equal(infinite.start_year, 2026);
  assert.equal(build([infinite]).played.length, 1);
  const paused = completionDate.withStatus({ ...infinite, start_year: 2017 }, 'Stopped', now);
  const resumed = completionDate.withStatus(paused, 'Infinite', new Date(2027, 0, 1));
  assert.equal(resumed.start_year, 2017);
  assert.equal(build([resumed], 2017).played.length, 1);
  assert.equal(build([resumed]).played.length, 0);
  assert.equal(completionDate.withStatus({ ...infinite, start_year: null }, 'Infinite', now).start_year, null);
  assert.equal(completionDate.withStatus({ ...game, start_year: null }, 'Infinite', now).start_year, 2026);
});

test('only games really played in the year make it into the rewind', () => {
  const games = [
    { id: 1, name: 'Finished this year', status: 'Finished', completion_date: '2026-02' },
    { id: 2, name: 'Playing since this year', status: 'Playing', completion_date: '2026' },
    { id: 3, name: 'Playing without a date', status: 'Playing' },
    { id: 4, name: 'Endless without a date', status: 'Infinite' },
    // A game that is not complete has no completion date, whatever is stored in the field.
    { id: 10, name: 'Playing with an old date', status: 'Playing', completion_date: '2008' },
    { id: 11, name: 'Endless with an old date', status: 'Infinite', completion_date: '2016' },
    // A stopped game belongs to the year it was last stopped, never to its completion date.
    { id: 5, name: 'Stopped this year', status: 'Stopped', stopped_date: '2026-04-02', completion_date: '2019' },
    { id: 6, name: 'Stopped in 2024', status: 'Stopped', stopped_date: '2024-08-15', completion_date: '2026' },
    // Everything below used to leak into the rewind.
    { id: 7, name: 'Stopped without a stop date', status: 'Stopped', completion_date: '2026' },
    { id: 8, name: 'Playing with an old stop date', status: 'Playing', stopped_date: '2022-01-01' },
    { id: 12, name: 'Backlog with a date', status: 'Not Started', completion_date: '2026', mark: 9 },
    { id: 13, name: 'Watched', status: 'Viewed', completion_date: '2026', mark: 9 },
    { id: 14, name: 'Hidden', status: 'Finished', completion_date: '2026', hidden: true },
    { id: 15, name: 'Merged', status: 'Finished', completion_date: '2026', merged_into_game_id: 1 },
    { id: 16, name: 'Finished without a date', status: 'Finished' },
    { id: 17, name: 'Stopped without a date', status: 'Stopped' },
    { id: 18, name: 'Finished last year', status: 'Finished', completion_date: '2025-12-31' },
    { id: 19, name: 'No status', completion_date: '2026' },
    { id: 20, name: 'Expansion', status: 'Finished', completion_date: '2026', is_dlc: true },
  ];
  const result = build(games);
  assert.deepEqual(names(result.played).sort(), [
    'Finished this year',
    'Playing since this year', 'Playing with an old date', 'Playing with an old stop date', 'Playing without a date',
    'Stopped this year',
  ]);
  assert.deepEqual(names(result.finished), ['Finished this year']);
  assert.deepEqual(names(result.dlcPlayed), ['Expansion']);
  assert.deepEqual(names(result.watched), ['Watched']);
  assert.deepEqual(names(result.abandoned), ['Stopped this year']);
  assert.deepEqual(plain(result.statuses), [{ name: 'Finished', value: 1 }, { name: 'Playing', value: 4 }, { name: 'Stopped', value: 1 }]);
  // Finished and stopped games reach a past year; games still being played never show up there.
  assert.deepEqual(names(build(games, 2008).played), []);
  assert.deepEqual(names(build(games, 2025).played), ['Finished last year']);
  assert.deepEqual(names(build(games, 2024).abandoned), ['Stopped in 2024']);
  assert.deepEqual(Array.from(rewind.rewindYears(games, NOW)), [2026, 2025, 2024]);
  assert.deepEqual(Array.from(rewind.rewindYears([{ id: 1, name: 'Future', status: 'Finished', completion_date: '2031' }], NOW)), [2026]);
});

test('Infinite games count once in their chosen start year, even after a later Steam sync', () => {
  const game = {
    id: 1, name: 'Isaac', status: 'Infinite', start_year: 2017, completion_date: '2021', stopped_date: '2026',
    playtime_mode: 'copies', copies: JSON.stringify([{ steam_appid: 42, playtime_hours: 504 }]),
  };
  const games = [game, { id: 2, name: 'Adventure', status: 'Playing', playtime_hours: 8 }];
  assert.deepEqual(Array.from(rewind.rewindYears(games, NOW)), [2026, 2017]);
  assert.deepEqual(names(build(games).mostPlayed), ['Adventure']);
  assert.equal(build(games).totalHours, 8);
  assert.equal(build(games, 2017).totalHours, 504);
  assert.deepEqual(plain(build(games, 2017).statuses), [{ name: 'Infinite', value: 1 }]);
  assert.equal(stats.calculateVideogameStats(games, NOW).totalPlaytime, 512);
  const synced = { ...game, copies: JSON.stringify([{ steam_appid: 42, playtime_hours: 505 }]) };
  assert.equal(build([synced], 2017).totalHours, 505);
  assert.equal(build([synced], 2027, { now: new Date(2027, 0, 1) }).totalHours, 0);
  assert.equal(build([{ ...game, start_year: 2026 }]).totalHours, 504);
  for (const start_year of [null, undefined, 0, 2027, 2020.5]) {
    assert.equal(rewind.rewindYearOf({ ...game, start_year }, 2026), null);
  }
  assert.equal(rewind.rewindYearOf({ ...game, status: 'Stopped' }, 2026), 2026);
  assert.equal(rewind.rewindYearOf({ ...game, status: 'Finished' }, 2026), 2021);
});

test('hours follow the playtime mode and count shared Steam time once', () => {
  const steam = hours => JSON.stringify([{ platform: 'PC', format: 'Digital', steam_appid: 42, playtime_hours: hours }]);
  const games = [
    { id: 1, name: 'Copy hours', status: 'Finished', completion_date: '2026', playtime_mode: 'copies', playtime_hours: 999, copies: steam(10) },
    { id: 2, name: 'Same Steam app', status: 'Playing', completion_date: '2026', playtime_mode: 'copies', copies: steam(10) },
    { id: 3, name: 'Excluded copy', status: 'Playing', completion_date: '2026', playtime_mode: 'copies',
      copies: JSON.stringify([{ platform: 'PC', format: 'Digital', steam_appid: 7, playtime_hours: 50, counts_toward_totals: false }]) },
    { id: 4, name: 'Own hours', status: 'Finished', completion_date: '2026', playtime_hours: 4, copies: steam(30) },
    { id: 5, name: 'No hours', status: 'Finished', completion_date: '2026' },
  ];
  const result = build(games);
  assert.equal(result.totalHours, 14);
  assert.equal(result.timedGames, 2);
  assert.equal(result.averageHours, 7);
  // Games without recorded time never enter an hours ranking.
  assert.deepEqual(names(result.mostPlayed), ['Copy hours', 'Own hours']);
  assert.equal(result.longestFinish.game.name, 'Copy hours');
  assert.equal(result.shortestFinish.game.name, 'Own hours');
  assert.equal(result.quickWins, 2);
  assert.equal(result.marathons, 0);
});

test('rating categories ignore unrated games and break ties with the personal ranking', () => {
  const games = [
    { id: 1, name: 'Ten A', status: 'Finished', completion_date: '2026', mark: 10, hype: 10 },
    { id: 2, name: 'Ten B', status: 'Finished', completion_date: '2026', mark: 10, hype: 6 },
    { id: 3, name: 'Seven', status: 'Finished', completion_date: '2026', mark: 7, hype: 10 },
    { id: 4, name: 'Unrated', status: 'Finished', completion_date: '2026', hype: 9, playtime_hours: 200 },
    { id: 5, name: 'Zero mark', status: 'Finished', completion_date: '2026', mark: 0 },
    { id: 6, name: 'Four', status: 'Finished', completion_date: '2026', mark: 4 },
  ];
  const result = build(games, 2026, { rankingIds: [2, 1, 3] });
  assert.deepEqual(names(result.topRated), ['Ten B', 'Ten A', 'Seven', 'Four']);
  assert.equal(result.gameOfTheYear.game.name, 'Ten B');
  assert.equal(result.lowestRated.game.name, 'Four');
  assert.equal(result.averageRating, 7.75);
  assert.equal(result.ratedGames, 4);
  assert.equal(result.perfectScores, 2);
  assert.equal(result.biggestSurprise.game.name, 'Ten B');
  assert.equal(result.biggestSurprise.delta, 4);
  assert.equal(result.biggestLetdown.game.name, 'Seven');
  // Without ratings the most played game takes the crown, and there is no worst of the year.
  const unrated = build([games[3]]);
  assert.equal(unrated.gameOfTheYear.game.name, 'Unrated');
  assert.equal(unrated.averageRating, null);
  assert.equal(unrated.lowestRated, null);
  assert.equal(build([games[0], games[1]]).lowestRated, null);
  assert.equal(build([games[0]]).biggestSurprise, null);
});

test('calendar categories need a month and are hidden for year-only dates', () => {
  const yearOnly = build([
    { id: 1, name: 'A', status: 'Finished', completion_date: '2026' },
    { id: 2, name: 'B', status: 'Finished', completion_date: '2026' },
  ]);
  assert.equal(yearOnly.monthly.length, 0);
  assert.equal(yearOnly.busiestMonth, null);
  assert.equal(yearOnly.firstFinish, null);
  const dated = build([
    { id: 1, name: 'March one', status: 'Finished', completion_date: '2026-03-10' },
    { id: 2, name: 'March two', status: 'Finished', completion_date: '2026-03' },
    { id: 3, name: 'January', status: 'Finished', completion_date: '2026-01-05' },
    { id: 4, name: 'Year only', status: 'Finished', completion_date: '2026' },
    { id: 5, name: 'Still playing', status: 'Playing', completion_date: '2026-06' },
  ]);
  assert.equal(dated.monthly.length, 12);
  assert.equal(dated.monthly.reduce((sum, row) => sum + row.games, 0), 3);
  assert.deepEqual(plain(dated.busiestMonth), { month: 'Mar', games: 2 });
  assert.equal(dated.firstFinish.game.name, 'January');
  assert.equal(dated.lastFinish.game.name, 'March one');
});

test('newest game follows release dates even if the older game was finished later', () => {
  const games = [
    { id: 1, name: 'Zeta', status: 'Finished', completion_date: '2026-12', publication_year: 2026, release_date: '2026-02-01' },
    { id: 2, name: 'Alpha', status: 'Finished', completion_date: '2026-11', publication_year: 2026, release_date: '2026-11-02' },
    { id: 3, name: 'Year only', status: 'Playing', publication_year: 2026 },
  ];
  const result = build(games);
  assert.equal(result.newestGame.game.name, 'Alpha');
  assert.equal(result.newestGame.releaseDate, '2026-11-02');
  assert.equal(result.oldestGame.game.name, 'Zeta');
  assert.equal(result.lastFinish.game.name, 'Zeta');
  assert.equal(build(games.map(game => ({ ...game, release_date: '2026-01-01' }))).newestGame, null);
});

test('release date takes precedence for release highlights, ages and decades, with a year fallback', () => {
  const games = [
    { id: 1, name: 'Original', status: 'Playing', publication_year: 2005, release_date: '2026-02-30' },
    { id: 2, name: 'New edition', status: 'Playing', publication_year: 1998, release_date: '2026-12-01' },
    { id: 3, name: 'Date only', status: 'Playing', release_date: '2025-02-10' },
  ];
  const result = build(games);
  assert.equal(result.newestGame.game.name, 'New edition');
  assert.equal(result.oldestGame.releaseDate, '2005');
  assert.equal(result.sameYearReleases, 1);
  assert.equal(result.deepCuts, 1);
  assert.deepEqual(plain(result.decades), [{ name: '2000s', games: 1 }, { name: '2020s', games: 2 }]);
  assert.equal(build([games[0], games[2]]).newestGame.game.name, 'Date only');
  assert.equal(build([{ ...games[0], publication_year: 2026 }, games[2]]).newestGame.releaseDate, '2026');
});

test('returning to the rewind picks up release edits and ignores a stale response', async () => {
  const document = new EventTarget();
  const window = new EventTarget();
  const old = Promise.withResolvers();
  const games = [
    { id: 1, name: 'A', status: 'Playing', release_date: '2026-01-10' },
    { id: 2, name: 'B', status: 'Playing', release_date: '2026-05-02' },
  ];
  let requests = 0;
  const fetchWithAuth = async url => {
    if (url === '/ranking') return Response.json({ game_ids: [1, 2] });
    if (++requests === 2) return old.promise;
    return Response.json(games);
  };
  const { watchVideogameStats } = load('../src/lib/watchVideogameStats.ts',
    { './api': { fetchWithAuth } }, { document, window, AbortController });
  const latest = [];
  const stop = watchVideogameStats(data => latest.push(build(data.games).newestGame.game.name));
  await new Promise(setImmediate);
  assert.deepEqual(latest, ['B']);
  window.dispatchEvent(new Event('focus'));
  document.hidden = true;
  document.dispatchEvent(new Event('visibilitychange'));
  const previous = Response.json(games);
  games[0].release_date = '2026-08-03';
  document.hidden = false;
  document.dispatchEvent(new Event('visibilitychange'));
  window.dispatchEvent(new Event('focus'));
  await new Promise(setImmediate);
  old.resolve(previous);
  await new Promise(setImmediate);
  assert.deepEqual(latest, ['B', 'A']);
  stop();
  window.dispatchEvent(new Event('focus'));
  assert.equal(requests, 3);
});

test('release, tag, platform and completion categories', () => {
  const games = [
    { id: 1, name: 'Classic', status: 'Finished', completion_date: '2026', publication_year: 1998, tags: 'RPG, rpg, Retro', playtime_hours: 60, completion_percentage: 100,
      copies: JSON.stringify([{ platform: 'Nintendo Switch', format: 'Physical' }, { platform: 'Nintendo Switch', format: 'Digital' }]),
      old_copies: JSON.stringify([{ console: 'PlayStation', playtime_hours: 5 }]) },
    { id: 2, name: 'Fresh', status: 'Playing', completion_date: '2026', publication_year: 2026, tags: '["RPG","Indie"]', playtime_hours: 10,
      copies: JSON.stringify([{ platform: 'PC', format: 'Digital' }]) },
    { id: 3, name: 'Remaster', status: 'Finished', completion_date: '2026', publication_year: 2030, completion_percentage: 40 },
    { id: 4, name: 'Undated release', status: 'Finished', completion_date: '2026' },
  ];
  const result = build(games);
  assert.equal(result.oldestGame.game.name, 'Classic');
  assert.equal(result.newestGame.game.name, 'Remaster');
  assert.equal(result.deepCuts, 1);
  assert.equal(result.sameYearReleases, 1);
  // The 2030 release is newer than the year played, so it is left out of the age average.
  assert.equal(result.averageAge, 14);
  assert.deepEqual(plain(result.decades), [{ name: '1990s', games: 1 }, { name: '2020s', games: 1 }, { name: '2030s', games: 1 }]);
  assert.deepEqual(plain(result.tags), [{ name: 'RPG', games: 2, hours: 70 }, { name: 'Retro', games: 1, hours: 60 }, { name: 'Indie', games: 1, hours: 10 }]);
  assert.deepEqual(plain(result.platforms), [
    { name: 'Nintendo Switch', games: 1, hours: 60 }, { name: 'PlayStation', games: 1, hours: 60 }, { name: 'PC', games: 1, hours: 10 },
  ]);
  assert.deepEqual(plain(result.formats.map(row => [row.name, row.games])), [['Digital', 2], ['Physical', 1]]);
  assert.deepEqual(names(result.completionists), ['Classic']);
  assert.equal(result.marathons, 1);
  assert.equal(result.persona, 'The RPG Specialist');
  assert.equal(build([games[0]]).newestGame, null);
});

test('spending uses the main currency and needs prices', () => {
  const games = [
    { id: 1, name: 'Bargain', status: 'Finished', completion_date: '2026', playtime_hours: 50,
      copies: JSON.stringify([{ platform: 'PC', format: 'Digital', price: 10, currency: 'EUR' }, { platform: 'Switch', format: 'Physical', price: 40, currency: 'EUR' }]) },
    { id: 2, name: 'Pricey', status: 'Finished', completion_date: '2026', playtime_hours: 0.5,
      copies: JSON.stringify([{ platform: 'PC', format: 'Digital', price: 70, currency: 'EUR' }]) },
    { id: 3, name: 'Dollars', status: 'Finished', completion_date: '2026', playtime_hours: 5,
      copies: JSON.stringify([{ platform: 'PC', format: 'Digital', price: 20, currency: 'USD' }]) },
    { id: 4, name: 'Free', status: 'Finished', completion_date: '2026', playtime_hours: 30,
      copies: JSON.stringify([{ platform: 'PC', format: 'Digital', price: 0, currency: 'EUR' }]) },
    { id: 5, name: 'Other year', status: 'Finished', completion_date: '2025', playtime_hours: 1,
      copies: JSON.stringify([{ platform: 'PC', format: 'Digital', price: 500, currency: 'EUR' }]) },
  ];
  const { spending } = build(games);
  assert.equal(spending.currency, 'EUR');
  assert.equal(spending.total, 120);
  assert.equal(spending.pricedGames, 2);
  assert.equal(spending.costPerHour, 120 / 50.5);
  assert.equal(spending.mostExpensive.entry.game.name, 'Pricey');
  // Half an hour is too little to judge value, so Pricey is not a candidate.
  assert.equal(spending.bestValue.entry.game.name, 'Bargain');
  assert.equal(spending.bestValue.perHour, 1);
  assert.equal(build([games[3]]).spending, null);
});

test('an empty year has nothing to show', () => {
  const result = build([{ id: 1, name: 'Backlog', status: 'Not Started' }]);
  assert.equal(result.played.length, 0);
  assert.equal(result.gameOfTheYear, null);
  assert.equal(result.averageHours, null);
  assert.equal(result.averageAge, null);
  assert.equal(result.spending, null);
  assert.equal(result.tags.length + result.platforms.length + result.statuses.length + result.decades.length, 0);
});
