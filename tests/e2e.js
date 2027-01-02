(async () => {
  const $ = id => document.getElementById(id), sleep = ms => new Promise(r => setTimeout(r, ms));
  const post = async (p, b = '') => { const r = await fetch(p, { method: 'POST', body: b }); if (!r.ok) throw new Error(await r.text()); return r; };
  let bad = 0; const part = new URLSearchParams(location.search).get('part') || '1', console_ = () => $('console').innerText.trim().split('\n').pop();
  const check = async (ok, what) => { if (!ok) bad++; await post('/print', `${ok ? '  ok  ' : 'FAILED'} ${what}`); };
  const pool = async () => (await post('/pool')).json();
  const idle = async () => { for (;;) { await sleep(20); if (!$('btnAppsAbort') || $('btnAppsAbort').disabled) return $('progressLabel').textContent; } };
  const press = async el => { (typeof el === 'string' ? $(el) : el).click(); return idle(); };
  const give = async (input, file) => { const d = new DataTransfer(); d.items.add(file); $(input).files = d.files; $(input).dispatchEvent(new Event('change')); await sleep(150); };
  const bytes = async u => new Uint8Array(await (await fetch(u)).arrayBuffer());
  const last = async () => { const s = window.saved[window.saved.length - 1]; return { name: s.name, data: await s.data }; };
  try {
    for (let i = 0; i < 200 && $('btnOnlineFw').disabled; i++) await sleep(25);
    const m = await (await fetch('/site/manifest-v2.json')).json(), names = m.apps.map(a => a.name);
    await check(!$('btnOnlineFw').disabled && document.querySelectorAll('#onlineAppsList .online-app').length === names.length, `release list: firmware and ${names.length} apps`);
    const old = await bytes('/old.bin');

    if (part === '1') {
    // a radio still on 1.x: nothing may be written
    await post('/load', 'old'); await post('/v2', '0'); await post('/log');
    let msg = await press('btnAppsScan');
    await check(/2\.0/.test(msg + $('console').textContent) && (await (await post('/log')).json()).length === 0, 'firmware 1.x: refused, no pool command sent');
    await check($('genWrong').style.display === '' && /1\.3\.8/.test($('genWrong').textContent) && document.querySelectorAll('#genBar a').length === 2, 'and the page for 1.x offered');
    msg = await press('btnPickInstalled');
    const ticked = [...document.querySelectorAll('#onlineAppsList input:checked')].length;
    await check(ticked >= 20, `apps of 1.x found and ticked: ${ticked} (${msg})`);

    // upgraded to 2.0: the same, then install
    await post('/v2', '1');
    await press('btnPickNone'); await press('btnPickInstalled');
    await check([...document.querySelectorAll('#onlineAppsList input:checked')].length === ticked, 'the same after the upgrade');
    msg = await press('btnOnlineApps');
    let p = await pool();
    await check(Object.keys(p).length === ticked, `installed: ${msg}`);
    const now = await bytes('/flash.bin');
    await check(now.every((v, i) => v === old[i] || (i >= 0x200000 && i < 0x300000) || i >= 0x354000), 'nothing outside the app pool changed');

    // everything, over what is there: updates keep their slot
    await press('btnPickAll'); msg = await press('btnOnlineApps');
    p = await pool();
    await check(Object.keys(p).length === names.length && names.every(n => p[n]), `all: ${msg}`);
    await press('btnAppsScan');
    await check(document.querySelectorAll('#appsTableBody [data-app-del]').length === names.length && !/undefined|NaN/.test($('appsTableBody').textContent), `list: ${$('appsStats').textContent}`);

    // backup of each kind of app is the file that was installed
    for (const want of ['APRS', 'Bad Apple', 'Sat']) {
      const i = m.apps.findIndex(a => a.name === want), row = [...document.querySelectorAll('#appsTableBody tr')].find(t => t.children[2].textContent === want);
      await press(row.querySelector('[data-app-bak]'));
      const f = await last(), orig = await bytes('/site/' + m.apps[i].file);
      await check(f.data.length === orig.length && f.data.every((v, k) => v === orig[k]), `backup of ${want}: ${f.name}, ${f.data.length} B, identical`);
    }
    // .app files by hand: a 2.0 one, one of 1.x
    const sat = await bytes('/site/' + m.apps.find(a => a.name === 'Sat').file), v1 = sat.slice(); v1[4] = 1;
    await give('appFileInput', new File([v1], 'Old.app')); await check($('btnAppsInstall').disabled, 'a 1.x .app is not taken');
    await give('appFileInput', new File([sat], 'Sat.app')); msg = await press('btnAppsInstall');
    await check(/1/.test(msg) && (await pool()).Sat[0] === p.Sat[0], `file: ${msg}`);

    // ---- language packs
    const packs = m.languages || [];
    await check(packs.length > 0 && document.querySelectorAll('#langList [data-lang]').length === packs.length && !/undefined|NaN|lang_/.test($('langCard').textContent), `languages: ${$('langList').textContent.trim()}`);
    const lp = packs[0], lf = await bytes('/site/' + lp.file), at = 0x1A6000, btn = () => document.querySelector(`[data-lang="${lp.tag}"]`);
    await post('/fw', 'v2.0.1'); const b0 = await bytes('/flash.bin'); msg = await press(btn());
    let fl = await bytes('/flash.bin'); await check(/2\.0\.2/.test($('console').textContent) && fl.every((v, i) => v === b0[i]), 'firmware 2.0.1: refused, nothing written');
    await post('/fw', 'v2.0.2'); msg = await press(btn()); fl = await bytes('/flash.bin');
    await check(lf.every((v, i) => v === fl[at + i]) && fl.every((v, i) => v === b0[i] || (i >= at && i < at + lf.length)), `installed: ${msg} ${console_()}`);
    msg = await press('btnLangCheck'); await check(msg.includes(lp.name) && msg.includes(String(lp.version)), `on the radio: ${msg}`);
    await post('/drop', '300'); msg = await press(btn()); await post('/drop', ''); fl = await bytes('/flash.bin');
    await check(fl.slice(at, at + 32).every(v => v === 255), 'broken off: no header, the radio shows English');
    const wrong = lf.slice(); wrong[5000] ^= 1; await give('langFileInput', new File([wrong], 'x.k10lang')); await idle();
    await check((await bytes('/flash.bin')).slice(at, at + 32).every(v => v === 255), 'a damaged file is not written');
    await give('langFileInput', new File([lf], 'x.k10lang')); msg = await idle(); fl = await bytes('/flash.bin'); await check(lf.every((v, i) => v === fl[at + i]), `a file of one's own: ${msg}`);
    msg = await press('btnLangRemove'); fl = await bytes('/flash.bin'); await check(fl.slice(at, at + 32).every(v => v === 255) && /English|英文/.test(msg), `removed: ${msg}`);
    msg = await press('btnLangCheck'); await check(/No language|没有/.test(msg), `then: ${msg}`);

    } else {
    await post('/load', 'old'); const sat = await bytes('/site/' + m.apps.find(a => a.name === 'Sat').file);
    await press('btnPickNone');
    for (const n of ['APRS', 'Bad Apple', 'Sat', 'Sokoban', 'CW Mem'])          // the list is drawn again after each click
      [...document.querySelectorAll('#onlineAppsList .online-app')].find(t => t.querySelector('.oa-name').firstChild.textContent.trim() === n).querySelector('input').click();
    await press('btnOnlineApps');
    // pictures
    await press('btnPicAddTx'); await press('btnPicAddRx'); msg = await press('btnPicAddTx');
    await check(['TX1', 'TX2', 'RX1'].every(n => $('picList').textContent.includes(n)) && (await pool()).TX1[1] === 32, `places: ${msg}`);
    const c = document.createElement('canvas'); c.width = 640; c.height = 480;
    const g = c.getContext('2d'); g.fillStyle = '#c03020'; g.fillRect(0, 0, 640, 240); g.fillStyle = '#2050c0'; g.fillRect(0, 240, 640, 240);
    await give('sstvFileInput', new File([await new Promise(r => c.toBlob(r))], 'a.png')); await sleep(300);
    $('picTitle').value = 'Q0TEST';
    const row = n => [...document.querySelectorAll('.pic-row')].find(r => r.textContent.startsWith(n));
    msg = await press(row('TX1').querySelector('.btn-primary'));
    await check(/TX1/.test(msg) && row('TX1').textContent.includes('Q0TEST'), `picture: ${msg}`);
    await press('btnSstvCheck'); await press(row('TX1').querySelectorAll('.btn-secondary')[0]);
    const f = await last(), bmp = await createImageBitmap(new Blob([f.data])); g.drawImage(bmp, 0, 0);
    const at = (x, y) => [...g.getImageData(x, y, 1, 1).data].slice(0, 3), near = (a, b) => a.every((v, i) => Math.abs(v - b[i]) < 6);
    await check(bmp.width === 320 && bmp.height === 240 && near(at(100, 50), [192, 48, 32]) && near(at(100, 200), [32, 80, 192]), `read back: ${f.name} ${at(100, 50)} / ${at(100, 200)}`);
    const before = await pool();
    const dump = await bytes('/flash.bin');

    // remove all apps, pictures stay; then back from the 4 MB backup
    msg = await press('btnAppsDelAll');
    await check(Object.keys(await pool()).sort().join() === 'RX1,TX1,TX2', `removed: ${msg}`);
    await press(row('TX2').querySelector('.btn-danger')); await press(row('TX1').querySelector('.btn-danger'));
    await give('fullRestoreInput', new File([dump], 'full.bin')); await sleep(300);
    $('selFullRegion').value = 'apps'; $('chkFullConfirm').click();
    msg = await press('btnFullRestore');
    p = await pool();
    await check(Object.keys(before).every(n => p[n] && p[n][0] === before[n][0]) && !/not:|没装上/.test($('console').textContent), `apps and pictures from a backup: ${msg} ${console_()}`);

    // whole image: channels come back, the pool and the slot-0 copy stay as they are
    const hurt = dump.slice(); hurt.fill(0x55, 0xC0000, 0xC0100); hurt.fill(0x66, 0x030000, 0x031000); hurt.fill(0x77, 0x331000, 0x332000);
    await post('/load', hurt);
    $('selFullRegion').value = 'all'; msg = await press('btnFullRestore');
    const after = await bytes('/flash.bin');
    await check(dump.every((v, i) => after[i] === v || (i >= 0x030000 && i < 0x031000) || (i >= 0x331000 && i < 0x332000)) && after[0x030000] === 0x66, `whole image: ${msg}`);

    // a 1.x backup: its apps are ticked, not written
    await post('/log'); await give('fullRestoreInput', new File([old], 'old.bin')); await sleep(300);
    $('selFullRegion').value = 'apps'; if (!$('chkFullConfirm').checked) $('chkFullConfirm').click(); await press('btnFullRestore');
    await check([...document.querySelectorAll('#onlineAppsList input:checked')].length === 48 && (await (await post('/log')).json()).length === 0, 'apps of a 1.x backup: ticked in the list, nothing written');

    // the radio stops answering in the middle of an update: that app is gone or whole, the others stay
    const all = await pool();
    await give('appFileInput', new File([sat], 'Sat.app')); await post('/drop', String(1 + 96 + 2 * Object.keys(all).length + 20)); msg = await press('btnAppsInstall'); await post('/drop');
    p = await pool();
    await check(Object.keys(all).every(n => n === 'Sat' || (p[n] && p[n][0] === all[n][0])) && !p.Sat, `cut off: ${console_()}`);
    msg = await press('btnAppsInstall'); await check((await pool()).Sat[0] === all.Sat[0], `and again: ${msg}`);

    // full: refused before anything is erased
    for (let i = 0; i < 14 && !/needs 128 KB|需要 128 KB/.test($('console').textContent); i++) await press('btnPicAddRx');
    await pool(); await check(/needs 128 KB|需要 128 KB/.test($('console').textContent), `pool full: ${console_()}`);

    }
    for (const l of ['en', 'zh']) { $('langBtn').click(); await sleep(50); const t = document.body.innerText; await check(!/undefined|\[object/.test(t) && !/0x27FFFF|64 ?槽|64 Slots/.test(document.body.textContent.split('(() =>')[0]), `texts (${l})`); }
    await check(window.outside.every(u => /abacus/.test(u)), `requests outside: ${window.outside.length} (counter only, blocked)`);
  } catch (e) { bad++; await post('/print', 'FAILED ' + (e.stack || e) + '\n' + $('console').innerText.slice(-1500)); }
  await post('/print', bad ? `${bad} failed` : 'all passed'); await post('/done', String(bad ? 1 : 0));
})();
