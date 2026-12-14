const assert = require('node:assert/strict');
const { test } = require('node:test');
const { MaRu, callGateway } = require('../dist/nodes/MaRu/MaRu.node.js');
const { MaRuApi } = require('../dist/credentials/MaRuApi.credentials.js');
const node = new MaRu();
function context(items, toolReply, url = 'https://gateway.example/mcp', tolerate = false) {
  const calls = [];
  return {
    calls,
    getInputData: () => items,
    getNode: () => ({ name: 'Mail.ru' }),
    continueOnFail: () => tolerate,
    getNodeParameter: (key, i) => items[i][key],
    getCredentials: async () => ({ url, token: 'fixture' }),
    helpers: {
      httpRequestWithAuthentication: async (name, options) => {
        assert.equal(name, 'maRuApi');
        assert.equal(options.disableFollowRedirect, true);
        calls.push(options.body);
        const { method, id } = options.body;
        if (method === 'initialize') return { id, result: { protocolVersion: '2025-11-25' } };
        if (method === 'notifications/initialized') return;
        return { id, result: toolReply };
      },
    },
  };
}
test('n8n package registers its node, credentials and all operations', () => {
  const pkg = require('../package.json');
  assert.equal(require('../' + pkg.n8n.nodes[0]).MaRu, MaRu);
  assert.equal(require('../' + pkg.n8n.credentials[0]).MaRuApi, MaRuApi);
  assert.equal(new MaRuApi().properties[1].typeOptions.password, true);
  const operations = node.description.properties[0].options.map((o) => o.value).sort();
  assert.deepEqual(operations, Object.keys(require('../nodes/MaRu/catalog.json')).sort());
});
test('poll keeps receipt and never auto-acknowledges', async () => {
  const ctx = context(
    [
      {
        operation: 'poll_new',
        poll_new_feed: 'morning',
        poll_new_account: 'qa@example.org',
        poll_new_folder: 'INBOX',
        poll_new_limit: 1,
        poll_new_include_existing: false,
      },
    ],
    { content: [{ type: 'text', text: '{"receipt":"batch","messages":[]}' }] },
  );
  const [items] = await node.execute.call(ctx);
  assert.equal(items[0].json.result.receipt, 'batch');
  assert.deepEqual(
    ctx.calls.map((r) => r.method),
    ['initialize', 'notifications/initialized', 'tools/call'],
  );
  assert.deepEqual(ctx.calls[2].params.arguments, {
    account: 'qa@example.org',
    feed: 'morning',
    folder: 'INBOX',
    limit: 1,
    include_existing: false,
  });
});
test('batch results keep item links and singleton lists', async () => {
  const ctx = context(
    [
      { operation: 'list_folders', list_folders_account: 'a@example.org' },
      { operation: 'list_folders', list_folders_account: 'b@example.org' },
    ],
    { content: [{ type: 'text', text: '{"folder":"INBOX"}' }] },
  );
  const [items] = await node.execute.call(ctx);
  assert.deepEqual(
    items.map((x) => x.pairedItem.item),
    [0, 1],
  );
  assert.deepEqual(items[1].json.result, [{ folder: 'INBOX' }]);
});
test('failed tools never become successes and insecure URLs are rejected before auth', async () => {
  const ctx = context(
    [{ operation: 'list_accounts' }],
    { isError: true, content: [{ type: 'text', text: 'Access denied' }] },
    undefined,
    true,
  );
  assert.match((await node.execute.call(ctx))[0][0].json.error, /Access denied/);
  const bad = context([{ operation: 'list_accounts' }], {}, 'http://bad.example/mcp', true);
  assert.match((await node.execute.call(bad))[0][0].json.error, /HTTPS/);
  assert.equal(bad.calls.length, 0);
});
test('structured list results retain their array shape', async () => {
  const folders = [{ folder: 'INBOX' }];
  const ctx = context([{ operation: 'list_folders', list_folders_account: 'a@example.org' }], {
    structuredContent: { result: folders },
  });
  const [items] = await node.execute.call(ctx);
  assert.deepEqual(items[0].json.result, folders);
});

test('sender lists and batched conversations retain all results including an empty list', async () => {
  const senders = [{ email: 'a@example.org', can_send: false }];
  const structured = context([], { structuredContent: { result: senders } });
  assert.deepEqual(await callGateway.call(structured, 'list_sending_addresses', {}), senders);
  const threads = [{ messages: [{ subject: 'A' }] }, { messages: [{ subject: 'B' }] }];
  const replies = context([], { content: threads.map(t => ({ type: 'text', text: JSON.stringify(t) })) });
  assert.deepEqual(await callGateway.call(replies, 'read_threads', { refs: [] }), threads);
  assert.deepEqual(await callGateway.call(context([], { content: [] }), 'list_sending_addresses', {}), []);
});

test('cleanup retains server retention unless the owner supplies days', async () => {
  const days = node.description.properties.find(p => p.name === 'cleanup_folder_days');
  assert.equal(days.default, '');
  const item = { operation: 'cleanup_folder', cleanup_folder_account: 'qa@example.org',
    cleanup_folder_role: 'drafts', cleanup_folder_days: days.default };
  const ctx = context([item, { ...item, cleanup_folder_days: '5' }], { structuredContent: {} });
  await node.execute.call(ctx);
  assert.equal(Object.hasOwn(ctx.calls[2].params.arguments, 'days'), false);
  assert.equal(ctx.calls[5].params.arguments.days, 5);
});

test('version checks preserve the setting unless explicitly changed', async () => {
  const automatic = node.description.properties.find(p => p.name === 'check_plugin_updates_automatic');
  const rows = [automatic.default, 'on', 'off'].map(value => ({
    operation: 'check_plugin_updates', check_plugin_updates_refresh: true,
    check_plugin_updates_automatic: value,
  }));
  const ctx = context(rows, { structuredContent: {} });
  await node.execute.call(ctx);
  assert.deepEqual(ctx.calls.filter(c => c.method === 'tools/call').map(c => c.params.arguments), [
    { refresh: true }, { refresh: true, automatic: true }, { refresh: true, automatic: false },
  ]);
});

function trigger() {
  const entry = require('../package.json').n8n.nodes.find(p => p.endsWith('/MaRuTrigger.node.js'));
  assert.ok(entry, 'Polling trigger must be registered in the installed package');
  const { MaRuTrigger } = require('../' + entry);
  const trigger = new MaRuTrigger();
  assert.equal(trigger.description.polling, true);
  return trigger;
}

const params = { account: 'qa@example.org', feed: 'orders', folder: 'INBOX', limit: 25, include_existing: false };
const batch = {
  messages: [{ ref: { account: params.account, folder: 'INBOX', validity: 2, uid: 19 } }],
  receipt: 'batch-A', has_more: true, start_after_uid: 18, folder: 'INBOX', feed: 'orders',
};
function pollContext(reply, input = params) {
  const ctx = context([], reply);
  ctx.getNodeParameter = key => input[key];
  return ctx;
}

test('trigger re-emits a pending batch until the workflow explicitly acknowledges it', async () => {
  const source = trigger();
  const ctx = pollContext({ structuredContent: batch });
  const first = await source.poll.call(ctx);
  const second = await source.poll.call(ctx);
  assert.deepEqual(first, [[{ json: { ...batch, account: params.account } }]]);
  assert.deepEqual(second, first);
  assert.deepEqual(ctx.calls.filter(c => c.method === 'tools/call').map(c => c.params),
    [{ name: 'poll_new', arguments: params }, { name: 'poll_new', arguments: params }]);
  const ack = context([{ operation: 'acknowledge_batch',
    ...Object.fromEntries(['account','folder','feed','receipt'].map(k => ['acknowledge_batch_' + k, first[0][0].json[k]])),
  }], { structuredContent: { advanced: true } });
  await node.execute.call(ack);
  assert.deepEqual(ack.calls[2].params, { name: 'acknowledge_batch', arguments: {
    account: 'qa@example.org', folder: 'INBOX', feed: 'orders', receipt: 'batch-A',
  } });
});

test('trigger skips idle polls but emits receipts when a pending batch was emptied', async () => {
  const source = trigger();
  const empty = { ...batch, messages: [], receipt: null, has_more: false };
  assert.equal(await source.poll.call(pollContext({ structuredContent: empty })), null);
  const removed = { ...empty, receipt: 'batch-A' };
  const result = await source.poll.call(pollContext({ content: [{ type: 'text', text: JSON.stringify(removed) }] }));
  assert.deepEqual(result, [[{ json: { ...removed, account: params.account } }]]);
});

test('trigger rejects the entire batch if any message lacks a matching mailbox and folder', async () => {
  const source = trigger();
  const ref = batch.messages[0].ref;
  for (const message of [
    { ref: { ...ref, uid: 20, account: 'other@example.org' } },
    { ref: { ...ref, uid: 20, folder: 'Archive' } },
    {},
    null,
  ]) {
    const ctx = pollContext({ structuredContent: { ...batch, messages: [...batch.messages, message] } });
    await assert.rejects(source.poll.call(ctx), /outside the selected mailbox or folder/);
  }
});

test('trigger fails closed on missing receipt, incorrect feed or gateway error', async () => {
  const source = trigger();
  for (const reply of [
    { structuredContent: { ...batch, receipt: null } },
    { structuredContent: { ...batch, feed: 'other' } },
    { structuredContent: { ...batch, folder: 'other' } },
    { isError: true, content: [{ type: 'text', text: 'Access denied' }] },
  ]) {
    const ctx = pollContext(reply);
    await assert.rejects(source.poll.call(ctx));
    assert.equal(ctx.calls.length, 3);
  }
});
