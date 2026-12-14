const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync('apps/static/slotting.js', 'utf8');
const start = source.indexOf('  async function readResponse(');
const end = source.indexOf('  const frame =', start);
const context = vm.createContext({});
vm.runInContext(source.slice(start, end) + '\nthis.readResponse=readResponse;', context);
(async () => {
  for (const status of [500, 502, 200]) {
    await assert.rejects(context.readResponse({status, ok: status === 200,
      json: async () => { throw new SyntaxError('Unexpected token'); }}),
    new RegExp('服务器返回无效响应.*HTTP ' + status));
  }
  await assert.rejects(context.readResponse({status: 422, ok: false,
    json: async () => ({detail: '缺少字段'})}), /缺少字段/);
  const data = {filename: 'orders.csv', rows: []};
  assert.strictEqual(await context.readResponse({ok: true, json: async () => data}), data);
  console.log('Slotting response UI checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
