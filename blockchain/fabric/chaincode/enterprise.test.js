// Test chaincode trên một ledger giả trong bộ nhớ. Chạy: npm ci && npm test
'use strict';

const assert = require('node:assert');
const crypto = require('node:crypto');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { test } = require('node:test');

const chaincode = require('./enterprise');

const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'chaincode-'));
test.after(() => fs.rmSync(folder, { recursive: true }));

// Tạo một chứng thư thử bằng openssl.
function certificate(name) {
    const file = path.join(folder, name + '.pem');
    execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=' + name,
        '-keyout', path.join(folder, name + '.key'), '-out', file], { stdio: 'ignore' });
    return file;
}

const GATEWAY = certificate('gateway');
const STRANGER = certificate('stranger');
process.env.ENTERPRISE_GATEWAY_CERT_PATH = GATEWAY;

function newKey(bits = 3072) {
    const { privateKey, publicKey } = crypto.generateKeyPairSync('rsa', { modulusLength: bits });
    const der = publicKey.export({ type: 'spki', format: 'der' });
    const fingerprint = crypto.createHash('sha256').update(der).digest('hex');
    return { privateKey, pem: publicKey.export({ type: 'spki', format: 'pem' }), fingerprint };
}

const KEY = newKey();

// Ledger giả: mỗi lần gọi là một giao dịch mới.
function newLedger() {
    const state = new Map();
    let count = 0;
    return {
        state,
        call(name, argument, { msp = 'Org1MSP', cert = GATEWAY } = {}) {
            count += 1;
            return chaincode[name]({
                getState: async key => state.get(key) ?? Buffer.alloc(0),
                putState: async (key, value) => { state.set(key, value); },
                getTxID: () => 'tx' + count,
                getCreator: () => ({ mspid: msp, idBytes: fs.readFileSync(cert) }),
            }, argument);
        },
    };
}

function manifestFor(key, changes = {}) {
    return {
        schema: 'contract-ledger-v1', operation_id: crypto.randomUUID(), kind: 'SIGN', company_id: 1,
        contract_id: 2, version_id: 3, version_number: 1, signer_id: 4, document_hash: 'a'.repeat(64),
        credential_fingerprint: key.fingerprint, ...changes,
    };
}

function signed(manifest, key, changes = {}) {
    const text = JSON.stringify(manifest);
    return JSON.stringify({
        manifest: text, signature: crypto.sign('sha256', Buffer.from(text), key.privateKey).toString('base64'),
        public_key_pem: key.pem, credential_owner: manifest.signer_id, credential_company: manifest.company_id,
        credential_approver: 5, ...changes,
    });
}

test('a signature is written once and read back', async () => {
    const ledger = newLedger();
    const manifest = manifestFor(KEY);
    const raw = signed(manifest, KEY);
    await assert.rejects(ledger.call('GetEnterpriseOperation', manifest.operation_id), /does not exist/);
    await ledger.call('CommitEnterpriseOperation', raw);
    const record = await ledger.call('GetEnterpriseOperation', manifest.operation_id);
    assert.strictEqual(JSON.parse(record).payload, raw);
    await ledger.call('CommitEnterpriseOperation', raw);
    assert.strictEqual(await ledger.call('GetEnterpriseOperation', manifest.operation_id), record);
    const other = signed({ ...manifest, document_hash: 'b'.repeat(64) }, KEY);
    await assert.rejects(ledger.call('CommitEnterpriseOperation', other), /already bound/);
});

test('a signature is bound to its version, company and an independent approver', async () => {
    const manifest = manifestFor(KEY);
    const replayed = JSON.parse(signed(manifest, KEY));
    replayed.manifest = JSON.stringify({ ...manifest, version_id: 99 });
    const refused = [
        JSON.stringify(replayed),
        signed(manifest, KEY, { credential_company: 99 }),
        signed(manifest, KEY, { credential_approver: 4 }),
        signed(manifest, KEY, { credential_approver: null }),
        signed(manifest, KEY, { signature: 'random-hash' }),
        signed(manifestFor(KEY, { operation_id: [crypto.randomUUID()] }), KEY),
        signed(manifestFor(KEY, { document_hash: ['a'.repeat(64)] }), KEY),
        '{"signature":"random-hash"}',
        'not json',
    ];
    const ledger = newLedger();
    for (const raw of refused) await assert.rejects(ledger.call('CommitEnterpriseOperation', raw));
    assert.strictEqual(ledger.state.size, 0);
});

test('an RSA key under 3072 bits is refused', async () => {
    const weak = newKey(2048);
    await assert.rejects(newLedger().call('CommitEnterpriseOperation', signed(manifestFor(weak), weak)), /RSA 3072/);
});

test('an anchor carries no signature', async () => {
    const ledger = newLedger();
    const manifest = manifestFor(KEY, { kind: 'ANCHOR' });
    await assert.rejects(ledger.call('CommitEnterpriseOperation', signed(manifest, KEY)), /masquerade/);
    await ledger.call('CommitEnterpriseOperation', signed(manifest, KEY, { signature: '', public_key_pem: '' }));
    assert.deepStrictEqual([...ledger.state.keys()], ['OP_' + manifest.operation_id]);
});

test('a key stays with its first owner, including one bound by the former Go chaincode', async () => {
    const ledger = newLedger();
    ledger.state.set('CREDENTIAL_' + KEY.fingerprint,
        Buffer.from(`{"Owner":4,"Company":1,"PublicKey":${JSON.stringify(KEY.pem)}}`));
    await ledger.call('CommitEnterpriseOperation', signed(manifestFor(KEY), KEY));
    await assert.rejects(ledger.call('CommitEnterpriseOperation', signed(manifestFor(KEY, { signer_id: 9 }), KEY)),
        /already belongs/);
});

test('a revoked key signs nothing more, and the first revocation is kept', async () => {
    const ledger = newLedger();
    assert.strictEqual(await ledger.call('GetEnterpriseCredentialRevocation', KEY.fingerprint), '');
    await ledger.call('RevokeEnterpriseCredential', KEY.fingerprint);
    const first = await ledger.call('GetEnterpriseCredentialRevocation', KEY.fingerprint);
    await ledger.call('RevokeEnterpriseCredential', KEY.fingerprint);
    assert.strictEqual(await ledger.call('GetEnterpriseCredentialRevocation', KEY.fingerprint), first);
    await assert.rejects(ledger.call('CommitEnterpriseOperation', signed(manifestFor(KEY), KEY)), /revoked/);
});

test('only the gateway certificate may call', async () => {
    const ledger = newLedger();
    for (const caller of [{ cert: STRANGER }, { msp: 'Org2MSP' }]) {
        await assert.rejects(ledger.call('CommitEnterpriseOperation', signed(manifestFor(KEY), KEY), caller), /unauthorized/);
        await assert.rejects(ledger.call('RevokeEnterpriseCredential', KEY.fingerprint, caller), /unauthorized/);
    }
});

test('a refusal reaches Fabric as a text message', async () => {
    const ContractVerify = require('./index');
    for (const [fcn, params] of [['CommitEnterpriseOperation', ['x']], ['Unknown', ['x']], ['HashExists', []]]) {
        const answer = await new ContractVerify().Invoke({
            getFunctionAndParameters: () => ({ fcn, params }),
            getCreator: () => ({ mspid: 'Org1MSP', idBytes: fs.readFileSync(GATEWAY) }),
        });
        assert.strictEqual(answer.status, 500);
        assert.strictEqual(typeof answer.message, 'string');
    }
});
