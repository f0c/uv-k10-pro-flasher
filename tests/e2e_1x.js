(async () => {
  const $ = id => document.getElementById(id), sleep = ms => new Promise(r => setTimeout(r, ms));
  const post = async (p, b = '') => { const r = await fetch(p, { method: 'POST', body: b }); if (!r.ok) throw new Error(await r.text()); return r; };
  let bad = 0; window.confirm = () => true;
  const check = async (ok, what) => { if (!ok) bad++; await post('/print', `${ok ? '  ok  ' : 'FAILED'} ${what}`); };
  const idle = async () => { for (;;) { await sleep(20); if ($('btnAppsAbort').disabled) return $('progressLabel').textContent; } };
  const press = async id => { $(id).click(); return idle(); };
  const give = async (input, file) => { const d = new DataTransfer(); d.items.add(file); $(input).files = d.files; $(input).dispatchEvent(new Event('change')); await sleep(200); };
  const bytes = async u => new Uint8Array(await (await fetch(u)).arrayBuffer());
  const same = (a, b) => a.length === b.length && a.every((v, i) => v === b[i]);
  try {
    for (let i = 0; i < 200 && $('btnOnlineFw').disabled; i++) await sleep(25);
    const m = await (await fetch('/site/manifest.json')).json();
    await check(m.version === '1.3.8' && /1\.3\.8/.test($('btnOnlineFw').textContent) && document.querySelectorAll('#onlineAppsList .online-app').length === m.apps.length, `1.3.8 and its ${m.apps.length} apps offered`);
    const old = await bytes('/old.bin'), pick = async (...names) => { await press('btnPickNone'); for (const n of names) [...document.querySelectorAll('#onlineAppsList .online-app')].find(t => t.querySelector('.oa-name').firstChild.textContent.trim() === n).querySelector('input').click(); };

    // the radio runs 2.0: whatever is pressed, not one byte is written
    await post('/load', 'old'); await post('/v2', '1'); await post('/log');
    await pick('Sat', 'Sokoban'); await press('btnOnlineApps'); await press('btnAppsScan'); await press('btnAppsDelAll');
    const hurt = old.slice(); hurt.fill(0x55, 0x0C0000, 0x0C0100); hurt.fill(0x66, 0x200000, 0x201000);
    await give('fullRestoreInput', new File([hurt], 'full.bin')); if (!$('chkFullConfirm').checked) $('chkFullConfirm').click();
    for (const r of ['all', 'apps']) { $('selFullRegion').value = r; await press('btnFullRestore'); }
    const did = await (await post('/log')).json();
    await check(did.length === 0 && same(await bytes('/flash.bin'), old), `firmware 2.0: refused, ${did.length} writing commands, the flash as it was`);
    await check($('genWrong').style.display === '' && /2\.0/.test($('genWrong').textContent), 'and the page for 2.0 offered');

    // the radio runs 1.3
    await post('/v2', '0'); let msg = await press('btnAppsScan');
    await check($('genWrong').style.display === 'none' && document.querySelectorAll('#appsTableBody [data-app-del]').length > 20, `firmware 1.3: ${msg}`);
    await post('/load', new Uint8Array(0x400000).fill(255));
    await pick('Sat', 'Sokoban', 'SW Radio'); msg = await press('btnOnlineApps');
    const f = await bytes('/flash.bin'), byName = n => m.apps.find(a => a.name === n);
    let found = 0;
    for (const n of ['Sat', 'Sokoban', 'SW Radio']) { const a = await bytes('/site/' + byName(n).file), dv = new DataView(a.buffer), c = dv.getUint32(8, true);
      for (let s = 0; s < 64; s++) { const b = 0x200000 + 0x2000 * s; if (same(f.subarray(b, b + 64), a.subarray(0, 64)) && same(f.subarray(b + 0x1000, b + 0x1000 + c), a.subarray(64, 64 + c))) found++; } }
    await check(found === 3, `installed in the fixed slots, byte for byte: ${found} (${msg})`);
    await check(f.every((v, i) => v === 255 || (i >= 0x200000 && i < 0x280000)), 'nothing outside the slots changed');
    for (const l of ['en', 'zh']) { $('langBtn').click(); await sleep(50); const t = document.body.innerText; await check(!/undefined|\[object/.test(t) && /1\.3\.8/.test($('genBar').textContent), `texts (${l})`); }
  } catch (e) { bad++; await post('/print', 'FAILED ' + (e.stack || e) + '\n' + $('console').innerText.slice(-1500)); }
  await post('/print', bad ? `${bad} failed` : 'all passed'); await post('/done', String(bad ? 1 : 0));
})();
