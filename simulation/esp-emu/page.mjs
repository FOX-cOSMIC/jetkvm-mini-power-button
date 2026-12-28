/* The Mini's page in a real browser, for real.py: node page.mjs <address> <its ports as JSON>
 * Every connection to 10.0.2.2 goes to the port of this computer that the emulator forwards. Says every second how the
 * page's connection for picture, keyboard and data is. */
import net from 'node:net';
import { createRequire } from 'node:module';
const { chromium } = createRequire(`${process.env.PB_WORK}/`)('playwright-core');
const [, , address, json] = process.argv, ports = JSON.parse(json);

// a SOCKS proxy that knows one host
const proxy = net.createServer(client => {
  client.on('error', () => {});
  client.once('data', () => {
    client.write(Buffer.from([5, 0]));
    client.once('data', wish => {
      const here = ports[`tcp:${wish.readUInt16BE(wish.length - 2)}`];
      const host = wish[3] === 1 ? wish.subarray(4, 8).join('.') : wish.subarray(5, 5 + wish[4]).toString();
      const mini = host === '10.0.2.2' && here;
      client.write(Buffer.from([5, mini ? 0 : 2, 0, 1, 0, 0, 0, 0, 0, 0]));
      if (!mini) return client.end();
      const server = net.connect(here, '127.0.0.1').on('error', () => client.destroy()).on('close', () => client.destroy());
      client.on('close', () => server.destroy()).pipe(server).pipe(client);
    });
  });
}).listen(0, '127.0.0.1');
await new Promise(ready => proxy.once('listening', ready));

const browser = await chromium.launch({ executablePath: process.env.PB_CHROMIUM, args: ['--disable-features=WebRtcHideLocalIpsWithMdns'],
  proxy: { server: `socks5://127.0.0.1:${proxy.address().port}` } });
const page = await browser.newPage({ ignoreHTTPSErrors: true });
await page.addInitScript(ports => {
  const { setRemoteDescription } = RTCPeerConnection.prototype;
  RTCPeerConnection.prototype.setRemoteDescription = function ({ type, sdp }) {
    window.connection = this;
    return setRemoteDescription.call(this, { type, sdp: sdp.replace(/10\.0\.2\.2 (\d+) typ/g, (_, port) => {
      if (!ports[`udp:${port}`]) console.error(`port ${port} is not forwarded`);
      return `127.0.0.1 ${ports[`udp:${port}`]} typ`;
    }) });
  };
}, ports);
page.on('console', message => message.text().includes('not forwarded') && console.log(message.text()));
await page.goto(address, { waitUntil: 'load', timeout: 120000 });
for (let x = 0; ; x = (x + 97) % 1000) {
  console.log(await page.evaluate(() => window.connection?.connectionState ?? 'none').catch(error => error.message));
  await page.mouse.move(100 + x, 300, { steps: 20 });
  await page.waitForTimeout(1000);
}
