/* stands in for navigator.serial: every write goes to tests/sim.py, its answer comes back as received bytes */
(() => {
  const post = (p, b) => fetch(p, { method: 'POST', body: b });
  class Port {
    async open() { this.q = []; this.w = null; this.shut = false; }
    async close() {}
    async setSignals() {}
    get readable() {
      return { getReader: () => ({
        read: async () => {
          while (!this.q.length && !this.shut) await new Promise(r => { this.w = r; });
          return this.q.length ? { value: this.q.shift(), done: false } : { done: true };
        },
        cancel: async () => { this.shut = true; if (this.w) this.w(); }, releaseLock() {}
      }) };
    }
    get writable() {
      return { getWriter: () => ({ write: async d => {
        const r = new Uint8Array(await (await post('/radio', d.slice())).arrayBuffer());
        // in two pieces, as a USB port may deliver it
        if (r.length) { const k = r.length >> 1; this.q.push(r.slice(0, k), r.slice(k)); if (this.w) this.w(); }
      }, releaseLock() {} }) };
    }
  }
  const port = new Port();
  Object.defineProperty(navigator, 'serial', { value: { requestPort: async () => port, addEventListener() {} }, configurable: true });
  const real = window.fetch;
  window.outside = [];                     // no request may leave this computer
  window.fetch = (u, o) => { const x = new URL(u, location.href); if (x.host !== location.host) { window.outside.push(x.href); return Promise.reject(new Error('offline')); } return real(u, o); };
  window.asked = []; window.confirm = t => { window.asked.push(t); return true; };
  window.saved = [];
  HTMLAnchorElement.prototype.click = function () { window.saved.push({ name: this.download, data: real(this.href).then(r => r.arrayBuffer()).then(b => new Uint8Array(b)) }); };
})();
