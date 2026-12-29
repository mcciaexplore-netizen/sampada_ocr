/**
 * Google Sheet writer for Sampada OCR. Set up once; then each person connects their own sheet in the app.
 * It writes as you, to a tab named "Sampada", in whichever sheet was pasted into the app, so that sheet
 * must be yours or shared with your Google account as Editor.
 *
 * 1. Go to script.google.com > New project. Paste this file over what is there.
 * 2. Project Settings > Script properties: add SECRET with a long random value.
 * 3. Deploy > New deployment > Web app. Execute as: Me. Who has access: Anyone.
 * 4. In Vercel (and .env): APPS_SCRIPT_URL = the web app URL, APPS_SCRIPT_SECRET = the same value.
 * 5. In the app: Records > paste the sheet's link > Connect.
 *
 * Rows are matched on the ID column, so a row sent twice updates itself instead of being added again,
 * and a card deleted in the app is removed from the sheet. A "Sampada" tab with other columns is refused.
 * After changing this file: Deploy > Manage deployments > edit > Version: New version.
 */
function doPost(e) {
  var lock = LockService.getScriptLock();
  try {
    var body = JSON.parse(e.postData.contents);
    var secret = PropertiesService.getScriptProperties().getProperty('SECRET');
    if (!secret || body.secret !== secret) return reply('error', 'Wrong secret.');
    lock.waitLock(30000);

    var sheet;
    try {
      var book = SpreadsheetApp.openById(body.sheetId);
      sheet = book.getSheetByName('Sampada') || book.insertSheet('Sampada');
      var head = sheet.getRange(1, 1, 1, body.headers.length);
      if (sheet.getLastRow() > 0 && head.getDisplayValues()[0].join('|') !== body.headers.join('|')) {
        return reply('error', 'This sheet has a "Sampada" tab with other columns. Rename that tab, then try again.');
      }
      // written every time, so "Connect" fails at once on a sheet that can only be viewed
      head.setValues([body.headers]);
      sheet.setFrozenRows(1);
    } catch (err) {
      return reply('error', 'Share the sheet with ' + Session.getEffectiveUser().getEmail() + ' as Editor, then try again.');
    }
    var last = sheet.getLastRow();
    var ids = last > 1 ? sheet.getRange(2, 1, last - 1, 1).getDisplayValues().map(function (r) { return r[0]; }) : [];

    var gone = (body.remove || []).map(String);
    for (var i = ids.length - 1; i >= 0; i--) { // bottom up, so row numbers above stay right
      if (gone.indexOf(ids[i]) !== -1) { sheet.deleteRow(i + 2); ids.splice(i, 1); }
    }

    body.rows.forEach(function (row) {
      var at = ids.indexOf(String(row[0]));
      if (at === -1) { at = ids.length; ids.push(String(row[0])); }
      if (at + 2 > sheet.getMaxRows()) sheet.insertRowsAfter(sheet.getMaxRows(), 1);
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

// The app reads "version" to tell this script from an older copy.
function reply(status, message) {
  return ContentService.createTextOutput(JSON.stringify({ status: status, message: message, version: 2 }))
    .setMimeType(ContentService.MimeType.JSON);
}
