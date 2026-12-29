// Runs apps-script/Code.gs against a fake spreadsheet.    node tests/test_code_gs.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');

function tab(rows = [], maxRows = 1000) {
  const t = {
    rows, maxRows,
    getLastRow: () => t.rows.length,
    getMaxRows: () => t.maxRows,
    insertRowsAfter: (_, n) => { t.maxRows += n; },
    setFrozenRows() {},
    deleteRow: (n) => { t.rows.splice(n - 1, 1); },
    getRange(row, col, height, width) {
      assert(row + height - 1 <= t.maxRows, 'outside the sheet');
      const read = () => Array.from({ length: height }, (_, i) =>
        Array.from({ length: width }, (_, j) => String((t.rows[row - 1 + i] || [])[col - 1 + j] ?? '')));
      return {
        getDisplayValues: read,
        setNumberFormat() {},
        setValues(values) {
          assert(!t.viewOnly, 'no permission');
          values.forEach((v, i) => { t.rows[row - 1 + i] = v.slice(); });
        },
      };
    },
  };
  return t;
}

const books = {};
global.LockService = { getScriptLock: () => ({ waitLock() {}, releaseLock() {} }) };
global.PropertiesService = { getScriptProperties: () => ({ getProperty: () => 's3cret' }) };
global.Session = { getEffectiveUser: () => ({ getEmail: () => 'owner@example.com' }) };
global.ContentService = { MimeType: {}, createTextOutput: (text) => ({ setMimeType: () => JSON.parse(text) }) };
global.SpreadsheetApp = {
  openById: (id) => {
    assert(books[id], 'no such sheet');
    return { getSheetByName: () => books[id].sampada, insertSheet: () => (books[id].sampada = tab()) };
  },
};

eval(fs.readFileSync(path.join(__dirname, '..', 'apps-script', 'Code.gs'), 'utf8')); // defines doPost

const HEADERS = ['ID', 'Name', 'Address', 'Sampada issue', 'Read by', 'Scanned (IST)'];
const post = (sheetId, extra = {}) => doPost({ postData: { contents: JSON.stringify(
  { secret: 's3cret', sheetId, headers: HEADERS, rows: [], remove: [], ...extra }) } });
const row = (id, name) => [id, name, 'Pune', 'May 2027', 'ocr', 'when'];
const names = (id) => books[id].sampada.rows.slice(1).map((r) => r[1]);
const OK = { status: 'ok', message: '', version: 2 };

// A new sheet gets the tab and headers, and the reply says which script this is.
books.fresh = {};
assert.deepStrictEqual(post('fresh'), OK);
assert.deepStrictEqual(books.fresh.sampada.rows, [HEADERS]);

// Rows the app wrote before are kept: a new card is added below, a changed one updates its own row.
books.old = { sampada: tab([HEADERS, row('1', 'Old one'), row('2', 'Old two')]) };
post('old', { rows: [row(7, 'New')] });
post('old', { rows: [row(7, 'New, edited')] });
assert.deepStrictEqual(names('old'), ['Old one', 'Old two', 'New, edited']);
post('old', { remove: [1, 7, 99] });
assert.deepStrictEqual(names('old'), ['Old two']);

// Someone's own "Sampada" tab with other columns is left as it is.
books.mine = { sampada: tab([['Month', 'Paid'], ['May', '600']]) };
assert.match(post('mine', { rows: [row(1, 'X')], remove: [2] }).message, /other columns/);
assert.deepStrictEqual(books.mine.sampada.rows, [['Month', 'Paid'], ['May', '600']]);

// A sheet that cannot be opened or written says who to share it with.
assert.match(post('unknown').message, /owner@example.com/);
books.locked = { sampada: Object.assign(tab(), { viewOnly: true }) };
assert.match(post('locked').message, /as Editor/);

// Rows keep fitting after the sheet's last grid row.
books.full = { sampada: tab([HEADERS], 1) };
assert.strictEqual(post('full', { rows: [row(1, 'Fits')] }).status, 'ok');

assert.strictEqual(post('fresh', { secret: 'wrong' }).message, 'Wrong secret.');
console.log('ok Code.gs');
