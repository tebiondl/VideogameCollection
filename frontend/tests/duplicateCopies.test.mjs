import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import * as react from 'react';
import * as jsxRuntime from 'react/jsx-runtime';

function loadModule(path, dependencies = {}) {
  const code = ts.transpileModule(readFileSync(new URL(path, import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const exports = {};
  vm.runInNewContext(code, { exports, require: name => dependencies[name] });
  return exports;
}
const helpers = loadModule('../src/lib/duplicateCopies.ts');
const ownedCopies = loadModule('../src/lib/ownedCopies.ts');
const { duplicateCopyChoices, selectedCopies } = helpers;
const { DuplicateCopiesPicker } = loadModule('../src/components/DuplicateCopiesPicker.tsx', {
  react, 'react/jsx-runtime': jsxRuntime, '../lib/duplicateCopies': helpers, '../lib/ownedCopies': ownedCopies,
});

const steam = { id: 'steam:42', name: 'Original Steam edition', platform: 'PC', format: 'Digital', source: 'Steam',
  steam_appid: 42, steam_imported: true, store_url: 'https://store.steampowered.com/app/42/',
  playtime_hours: 123.5, price: 19.99, currency: 'EUR', counts_toward_totals: false };
const physical = { id: 'switch', name: 'Complete edition', platform: 'Nintendo Switch', format: 'Physical',
  region: 'Spain', source: 'Retail', price: 35, currency: 'EUR',
  physical_item: { id: 8, games: [{ id: 2, name: 'Other game' }] } };

test('updating with no new copies keeps every existing copy and all Steam metadata', () => {
  const choices = duplicateCopyChoices([steam, physical], []);
  assert.deepEqual(JSON.parse(selectedCopies(choices, new Set(choices.map(choice => choice.key)))), [steam, physical]);
});

test('existing and new copies can be kept together or selected independently', () => {
  const choices = duplicateCopyChoices([steam], [physical]);
  const all = new Set(choices.map(choice => choice.key));
  assert.deepEqual(JSON.parse(selectedCopies(choices, all)), [steam, physical]);
  all.delete(choices[1].key);
  assert.deepEqual(JSON.parse(selectedCopies(choices, all)), [steam]);
  assert.deepEqual(JSON.parse(selectedCopies(choices, new Set([choices[1].key]))), [physical]);
  assert.equal(selectedCopies(choices, new Set()), null);
});

test('a repeated Steam app or copy ID keeps the existing identity and its details once', () => {
  const choices = duplicateCopyChoices([steam, physical], [
    { ...steam, id: 'different-id', playtime_hours: 0 },
    { ...physical, price: 0 },
  ]);
  assert.deepEqual(JSON.parse(selectedCopies(choices, new Set(choices.map(choice => choice.key)))), [steam, physical]);
});

test('distinct physical copies on the same platform and store remain separate choices', () => {
  const choices = duplicateCopyChoices([physical], [{ ...physical, id: 'another-cartridge' }]);
  assert.equal(choices.length, 2);
  assert.equal(new Set(choices.map(choice => choice.key)).size, 2);
});

test('copies without IDs can be chosen independently', () => {
  const choices = duplicateCopyChoices([{ platform: 'PC' }], [{ platform: 'PC' }]);
  assert.equal(choices.length, 2);
  assert.equal(JSON.parse(selectedCopies(choices, new Set([choices[1].key]))).length, 1);
});

test('old copies keep reacquisition history even when the Steam app is the same', () => {
  const old = [{ id: 'old-1', console: 'PC', steam_appid: 42, playtime_hours: 30 }];
  const added = [{ id: 'old-2', console: 'PC', steam_appid: 42, playtime_hours: 10 }];
  const choices = duplicateCopyChoices(old, added, false);
  assert.deepEqual(JSON.parse(selectedCopies(choices, new Set(choices.map(choice => choice.key)))), [...old, ...added]);
});

test('copy picker displays current, new and historical copies selected by default', () => {
  const html = renderToStaticMarkup(createElement(DuplicateCopiesPicker, {
    existing: { name: 'Test game', copies: JSON.stringify([steam]), old_copies: JSON.stringify([{ console: 'Nintendo DS', playtime_hours: 12 }]) },
    incoming: { copies: JSON.stringify([physical]) }, isSaving: false, onBack() {}, onConfirm() {},
  }));
  assert.equal((html.match(/type="checkbox"/g) || []).length, 3);
  assert.equal((html.match(/checked=""/g) || []).length, 3);
  for (const text of ['Original Steam edition', '123.5 h', 'App 42', 'Complete edition', 'Nintendo DS', 'Already in your collection', 'From the new game', 'Shared with Other game']) {
    assert.ok(html.includes(text), text);
  }
});
