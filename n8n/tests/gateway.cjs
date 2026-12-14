const assert = require('node:assert/strict');
const { MaRu } = require('../dist/nodes/MaRu/MaRu.node.js');
const { MaRuTrigger } = require('../dist/nodes/MaRu/MaRuTrigger.node.js');
const node = new MaRu();
const url = process.argv[2];

function context(operation, parameters, token) {
  return {
    getInputData: () => [{}],
    getNode: () => ({ name: 'Mail.ru' }),
    continueOnFail: () => true,
    getNodeParameter: (key) => (key === 'operation' ? operation : parameters[key]),
    getCredentials: async () => ({ url, token }),
    helpers: {
      async httpRequestWithAuthentication(name, options) {
        assert.equal(name, 'maRuApi');
        const response = await fetch(options.url, {
          method: options.method,
          headers: {
            ...options.headers,
            'Content-Type': 'application/json',
            Authorization: 'Bearer ' + token,
          },
          body: JSON.stringify(options.body),
          redirect: 'error',
        });
        if (!response.ok) throw Object.assign(new Error(), { statusCode: response.status });
        const body = await response.text();
        return body ? JSON.parse(body) : undefined;
      },
    },
  };
}
async function execute(operation, parameters, token) {
  return (await node.execute.call(context(operation, parameters, token)))[0][0].json;
}
(async () => {
  const token = process.env.TEST_MA_RU_TOKEN;
  const listed = await execute('list_accounts', {}, token);
  assert.deepEqual(listed.result.accounts, [{ email: 'fixture@example.org', mode: 'read' }]);
  const unknown = await execute(
    'list_folders',
    { list_folders_account: 'absent@example.org' },
    token,
  );
  assert.match(unknown.error, /Подключите этот ящик/);
  const denied = await execute('list_accounts', {}, 'invalid');
  assert.match(denied.error, /HTTP 401/);
  const source = new MaRuTrigger();
  const poll = (feed = 'orders', folder = 'INBOX') => source.poll.call(context('', {
    account: 'fixture@example.org', feed, folder, limit: 1, include_existing: true,
  }, token));
  const ack = async (batch, decision = {}) => (await execute('acknowledge_batch', {
    acknowledge_batch_account: batch.account, acknowledge_batch_folder: batch.folder,
    acknowledge_batch_feed: batch.feed, acknowledge_batch_receipt: batch.receipt,
    ...decision,
  }, token)).result.advanced;
  const first = (await poll())[0][0].json;
  assert.equal(first.messages.length, 1);
  assert.equal(first.has_more, true);
  assert.equal((await poll())[0][0].json.receipt, first.receipt);
  assert.equal(await ack(first), true);
  const second = (await poll())[0][0].json;
  assert.notEqual(second.receipt, first.receipt);
  assert.equal(await ack(first), false);
  assert.equal((await poll())[0][0].json.receipt, second.receipt);
  assert.equal(await ack(second), true);
  assert.equal(await poll(), null);
  const moved = (await poll('moved', 'Orders'))[0][0].json;
  assert.deepEqual(moved.messages, []);
  assert.deepEqual(moved.missing_uids, [1]);
  assert.equal(await ack(moved), false);
  assert.equal(await ack(moved, { acknowledge_batch_skip_missing_uids: '[1]' }), true);
  assert.equal(await poll('moved', 'Orders'), null);
  const legacy = (await poll('legacy'))[0][0].json;
  assert.equal(legacy.legacy_gap, true);
  assert.equal(await ack(legacy), false);
  assert.equal(await ack(legacy, { acknowledge_batch_confirm_legacy_gap: true }), true);
  console.log('Verified HTTPS credential checks, trigger retries, stale receipts, missing UIDs and legacy gaps.');
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
