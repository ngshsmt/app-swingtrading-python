// notion_to_sheets.gs

function getConfiguration() {
  const props = PropertiesService.getScriptProperties();
  return {
    NOTION_API_KEY: props.getProperty('NOTION_API_KEY'),
    NOTION_DATABASE_ID: props.getProperty('NOTION_DATABASE_ID'),
    SHEET_NAME: 'シート1(GAS連携中)'
  };
}

function syncNotionToSheets() {
  const config = getConfiguration();
  
  const orderedPages = fetchOrderedPagesFromNotion(config);
  if (orderedPages.length === 0) {
    Logger.log('「注文済」の新規レコードはありません。');
    return;
  }

  const sheet = SpreadsheetApp.getActiveSpreadsheet().getSheetByName(config.SHEET_NAME);
  if (!sheet) {
    Logger.log('エラー: 指定されたシートが見つかりません -> ' + config.SHEET_NAME);
    return;
  }

  orderedPages.forEach(page => {
    const props = page.properties;
    
    // プロパティ値の抽出
    const titleText = props['銘柄'] && props['銘柄'].title.length > 0 ? props['銘柄'].title[0].plain_text : '';
    const codeMatch = titleText.match(/^(\d{4})\s*(.*)$/);
    const code = codeMatch ? codeMatch[1] : '';
    const companyName = codeMatch ? codeMatch[2] : titleText;

    const dateStr = props['日付'] && props['日付'].date ? props['日付'].date.start : '';
    const signal = props['シグナル'] && props['シグナル'].select ? props['シグナル'].select.name : '';
    const closePrice = props['終値'] && props['終値'].number ? props['終値'].number : '';
    const stopLossPrice = props['想定損切り価格'] && props['想定損切り価格'].number ? props['想定損切り価格'].number : '';

    if (signal === 'Exit L' || signal === 'Exit S') {
      // 消灯シグナル（手仕舞い）の場合：保有中ポジションの消灯日付（D列）を更新
      closePosition(sheet, code, dateStr);
    } else {
      // エントリーシグナル（Long / Short）の場合：新規行を19列レイアウトで追加
      insertNewPosition(sheet, dateStr, code, companyName, signal, closePrice, stopLossPrice);
    }

    // 重複防止のため、Notionのステータスを「転記済」に更新
    updateNotionStatus(page.id, '転記済', config.NOTION_API_KEY);
  });

  Logger.log(orderedPages.length + ' 件のレコードを更新しました。');
}

// 新規エントリー行の挿入
function insertNewPosition(sheet, dateStr, code, companyName, signal, closePrice, stopLossPrice) {
  const targetRow = getFirstEmptyRowInColumnB(sheet);
  const prevNo = targetRow > 2 ? sheet.getRange(targetRow - 1, 1).getValue() : 0;
  const newNo = (typeof prevNo === 'number' && prevNo > 0) ? prevNo + 1 : targetRow - 1;

// A列〜S列（全19列）のデータ配列構築
  const rowData = [
    newNo,                                                      // A列: 項番
    dateStr,                                                    // B列: エントリー点灯日付（注文前日 / Notion転記）
    "",                                                         // C列: エントリー日（後続の追跡処理で確定記入）
    "",                                                         // D列: 消灯日付
    "",                                                         // E列: 手仕舞い日付（後続の追跡処理で確定記入）
    code,                                                       // F列: 銘柄コード
    companyName,                                                // G列: 銘柄
    signal,                                                     // H列: 売買方向 (Long / Short)
    "",                                                         // I列: 元本（手動入力）
    "",                                                         // J列: 損失許容率[%]（手動入力）
    `=IF(AND(I${targetRow}<>"",J${targetRow}<>""),I${targetRow}*J${targetRow},"")`, // K列: 損失許容額
    closePrice,                                                 // L列: 想定エントリー価格（Notion転記）
    "",                                                         // M列: エントリー価格（後続の追跡処理で確定記入）
    stopLossPrice,                                              // N列: 想定損切り価格（Notion転記）
    "",                                                         // O列: 利確価格（目安）（手動入力）
    "",                                                         // P列: 手仕舞い価格（後続の追跡処理で確定記入）
    `=IF(AND(M${targetRow}<>"",P${targetRow}<>""), IF(H${targetRow}="Short", (M${targetRow}-P${targetRow})/M${targetRow}, (P${targetRow}-M${targetRow})/M${targetRow}), "")`, // Q列: 確定損益率[%] (P列の手仕舞い価格を参照)
    `=IFERROR(ROUNDDOWN(K${targetRow}/ABS(IF(M${targetRow}<>"",M${targetRow},L${targetRow})-N${targetRow}),0),0)`, // R列: 発注株数（M列未入力時は想定価格L列を参照）
    `=IFERROR(IF(M${targetRow}<>"",M${targetRow},L${targetRow})*R${targetRow},0)`                                  // S列: 発注 円換算（M列未入力時は想定価格L列を参照）
  ];

  sheet.getRange(targetRow, 1, 1, rowData.length).setValues([rowData]);
}

// 保有中ポジションの消灯（手仕舞い: Exit L / Exit S）処理
function closePosition(sheet, code, exitDateStr) {
  const data = sheet.getDataRange().getValues();
  // 過去行を逆順に検索（最新の保有中ポジションを特定）
  for (let i = data.length - 1; i >= 1; i--) {
    const rowCode = String(data[i][5]); // F列: 銘柄コード
    const exitDate = data[i][3];        // D列: 消灯日付

    if (rowCode === code && (exitDate === "" || exitDate === null)) {
      sheet.getRange(i + 1, 4).setValue(exitDateStr); // D列に消灯日付を記入
      Logger.log(`銘柄コード ${code} のポジション（行: ${i + 1}）を消灯（${exitDateStr}）しました。`);
      return;
    }
  }
  Logger.log(`警告: 銘柄コード ${code} の未決済ポジションが見つかりませんでした。`);
}

// B列（エントリー点灯日付）基準の最初の空行を取得
function getFirstEmptyRowInColumnB(sheet) {
  const values = sheet.getRange("B:B").getValues();
  for (let i = 1; i < values.length; i++) {
    if (values[i][0] === "" || values[i][0] === null) {
      return i + 1;
    }
  }
  return values.length + 1;
}

function fetchOrderedPagesFromNotion(config) {
  const url = `https://api.notion.com/v1/databases/${config.NOTION_DATABASE_ID}/query`;
  const payload = {
    filter: {
      property: 'ステータス',
      status: {
        equals: '注文済'
      }
    }
  };

  const options = {
    method: 'post',
    headers: {
      'Authorization': `Bearer ${config.NOTION_API_KEY}`,
      'Content-Type': 'application/json',
      'Notion-Version': '2022-06-28'
    },
    payload: JSON.stringify(payload),
    muteHttpExceptions: true
  };

  const response = UrlFetchApp.fetch(url, options);
  const json = JSON.parse(response.getContentText());
  return json.results || [];
}

function updateNotionStatus(pageId, newStatus, apiKey) {
  const url = `https://api.notion.com/v1/pages/${pageId}`;
  const payload = {
    properties: {
      'ステータス': {
        status: {
          name: newStatus
        }
      }
    }
  };

  const options = {
    method: 'patch',
    headers: {
      'Authorization': `Bearer ${apiKey}`,
      'Content-Type': 'application/json',
      'Notion-Version': '2022-06-28'
    },
    payload: JSON.stringify(payload),
    muteHttpExceptions: true
  };

  UrlFetchApp.fetch(url, options);
}