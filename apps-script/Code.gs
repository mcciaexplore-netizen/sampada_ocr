/**
 * Google Sheet receiver for Sampada OCR. Use a new sheet, separate from any other app's.
 *
 * 1. Make a new Google Sheet. Extensions > Apps Script. Paste this file over what is there.
 * 2. Project Settings > Script properties: add SECRET with a long random value.
 * 3. Deploy > New deployment > Web app. Execute as: Me. Who has access: Anyone.
 * 4. In Vercel (and .env): APPS_SCRIPT_URL = the web app URL, APPS_SCRIPT_SECRET = the same value.
 *
 * Rows are matched on the ID column, so a row sent twice updates itself instead of being added again.
 */
function doPost(e) {
  var lock = LockService.getScriptLock();
  try {
    var body = JSON.parse(e.postData.contents);
    var secret = PropertiesService.getScriptProperties().getProperty('SECRET');
    if (!secret || body.secret !== secret) return reply('error', 'Wrong secret.');
    lock.waitLock(30000);

    var book = SpreadsheetApp.getActiveSpreadsheet();
    var sheet = book.getSheetByName('Sampada') || book.insertSheet('Sampada');
    if (sheet.getLastRow() === 0) {
      sheet.appendRow(body.headers);
      sheet.setFrozenRows(1);
    }
    var last = sheet.getLastRow();
    var ids = last > 1 ? sheet.getRange(2, 1, last - 1, 1).getDisplayValues().map(function (r) { return r[0]; }) : [];

    body.rows.forEach(function (row) {
      var at = ids.indexOf(String(row[0]));
      if (at === -1) { at = ids.length; ids.push(String(row[0])); }
      var range = sheet.getRange(at + 2, 1, 1, row.length);
      range.setNumberFormat('@'); // plain text: label text never runs as a formula
      range.setValues([row.map(String)]);
    });
    return reply('ok', '');
  } catch (err) {
    return reply('error', String(err));
  } finally {
    lock.releaseLock();
  }
}

function reply(status, message) {
  return ContentService.createTextOutput(JSON.stringify({ status: status, message: message }))
    .setMimeType(ContentService.MimeType.JSON);
}
