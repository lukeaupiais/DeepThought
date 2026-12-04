// The desktop shell's service start-up and settings, without a window: a
// stand-in command plays `deepthought-graph view`.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const { options, startService, EXTERNAL } = require('../main.js');

function fakeCommand(script) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'dt-desktop-'));
  const file = path.join(dir, 'fake-graph');
  fs.writeFileSync(file, `#!${process.execPath}\n${script}\n`, { mode: 0o755 });
  return file;
}

test('settings come from the environment and the command line', () => {
  const saved = { ...process.env };
  process.env.DEEPTHOUGHT_GRAPH = '/opt/dt';
  process.env.DEEPTHOUGHT_PLANS = '';
  try {
    assert.deepEqual(options(['--plans', 'plans', '--url', 'http://127.0.0.1:9/']), {
      command: '/opt/dt',
      plans: path.resolve('plans'),
      url: 'http://127.0.0.1:9/',
    });
  } finally {
    process.env = saved;
  }
});

test('the service is started on a free port and its URL is read', async (t) => {
  const command = fakeCommand(
    "process.stderr.write('starting\\n');" +
      "setTimeout(() => process.stderr.write('DeepThought viewer at http://127.0.0.1:43123/ (Ctrl+C stops it)\\n'), 50);" +
      "require('fs').writeFileSync(process.env.ARGS_OUT, JSON.stringify(process.argv.slice(2)));" +
      'setInterval(() => {}, 1000);',
  );
  const argsOut = path.join(os.tmpdir(), `dt-args-${process.pid}.json`);
  process.env.ARGS_OUT = argsOut;
  const service = startService({ command, plans: '/work/plans' });
  t.after(() => service.child.kill());
  assert.equal(await service.url, 'http://127.0.0.1:43123/');
  assert.deepEqual(JSON.parse(fs.readFileSync(argsOut, 'utf8')), ['view', '--port', '0', '--plans', '/work/plans']);
});

test('a service that stops or cannot start says why', async () => {
  const failing = fakeCommand("process.stderr.write('Graph operation failed (ServiceUnavailable)\\n'); process.exit(2);");
  await assert.rejects(startService({ command: failing }).url, /exit 2[\s\S]*ServiceUnavailable/);
  await assert.rejects(startService({ command: '/nonexistent/deepthought-graph' }).url, /could not start/);
});

test('only editor and file links leave the window', () => {
  for (const url of ['vscode://file/a.py:3', 'file:///a.py', 'idea://open?file=a']) assert.ok(EXTERNAL.test(url), url);
  for (const url of ['https://example.com', 'http://127.0.0.1:1/', 'javascript:alert(1)']) assert.ok(!EXTERNAL.test(url), url);
});
