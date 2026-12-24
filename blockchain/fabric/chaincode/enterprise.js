// Phần chaincode kiểm tra và ghi yêu cầu ký hợp đồng lên ledger.
// Gọi từ ngoài vào qua Fabric Gateway (gateway/server.js), index.js chuyển tới đúng hàm ở đây.
'use strict';

const crypto = require('crypto');
const fs = require('fs');

const OPERATION_ID = /^[0-9a-f-]{36}$/;
const SHA256_HEX = /^[0-9a-f]{64}$/;

// ========================================================================================
// 1. GHI MỘT YÊU CẦU (hàm chính, gọi lần lượt các bước ở mục 2)
// ========================================================================================

// Ghi một yêu cầu lên ledger. Gửi lại đúng nội dung cũ thì bỏ qua; cùng mã mà khác nội dung, hoặc
// khóa đã bị thu hồi thì từ chối.
// Được gọi bởi: POST /enterprise/commit (server.js)
async function CommitEnterpriseOperation(stub, raw) {
    requireEnterpriseGateway(stub);
    const { manifest, envelope } = validateEnterpriseEnvelope(raw);
    const key = 'OP_' + manifest.operation_id;
    const payloadHash = sha256(raw);
    const existing = await readState(stub, key);
    if (existing) {
        if (JSON.parse(existing).payload_hash !== payloadHash) {
            throw new Error('operation ID already bound to different payload');
        }
        return '';
    }
    if (manifest.kind === 'SIGN') await bindCredential(stub, manifest, envelope);
    const record = {
        payload: raw,
        payload_hash: payloadHash,
        tx_id: stub.getTxID(),
        company_id: manifest.company_id,
    };
    await stub.putState(key, Buffer.from(JSON.stringify(record)));
    return '';
}

// ========================================================================================
// 2. CÁC BƯỚC KIỂM TRA, theo đúng thứ tự chạy
// ========================================================================================

// Chỉ cho tài khoản của Fabric Gateway gọi vào: đúng tổ chức và đúng chứng thư.
// Được gọi bởi: mọi hàm SmartContract trong file này, trừ HashExists
function requireEnterpriseGateway(stub) {
    const caller = stub.getCreator();
    if (caller.mspid !== 'Org1MSP') throw new Error('unauthorized application MSP');
    const trusted = new crypto.X509Certificate(fs.readFileSync(process.env.ENTERPRISE_GATEWAY_CERT_PATH));
    const supplied = new crypto.X509Certificate(Buffer.from(caller.idBytes));
    if (!supplied.raw.equals(trusted.raw)) throw new Error('unauthorized gateway certificate');
}

// Đọc gói gửi lên và kiểm tra lại từ đầu, không tin phần kiểm tra của web: đủ thông tin, khóa đúng
// chủ và được người khác duyệt, chữ ký đúng. Trả về manifest (nội dung đã ký) và cả gói.
// Được gọi bởi: CommitEnterpriseOperation
function validateEnterpriseEnvelope(raw) {
    const envelope = parseObject(raw, 'envelope');
    const manifest = parseObject(envelope.manifest, 'manifest');
    const ids = [manifest.company_id, manifest.contract_id, manifest.version_id, manifest.signer_id, manifest.version_number];
    if (manifest.schema !== 'contract-ledger-v1' || !matches(manifest.operation_id, OPERATION_ID) ||
        !ids.every(isId) || !matches(manifest.document_hash, SHA256_HEX)) {
        throw new Error('invalid version-bound manifest');
    }

    // ANCHOR: chỉ ghi mã băm của file, không có chữ ký.
    if (manifest.kind === 'ANCHOR') {
        if (envelope.signature || envelope.public_key_pem) throw new Error('anchor cannot masquerade as signature');
        return { manifest, envelope };
    }

    // SIGN: khóa phải của chính người ký, đúng công ty, và do người khác duyệt.
    if (manifest.kind !== 'SIGN' || envelope.credential_owner !== manifest.signer_id ||
        envelope.credential_company !== manifest.company_id ||
        !isId(envelope.credential_approver) || envelope.credential_approver === manifest.signer_id) {
        throw new Error('credential owner, company or independent approval mismatch');
    }
    const { key, fingerprint } = readPublicKey(envelope.public_key_pem);
    if (fingerprint !== manifest.credential_fingerprint) throw new Error('credential fingerprint mismatch');
    const signature = Buffer.from(String(envelope.signature), 'base64');
    // Buffer bỏ qua ký tự lạ, nên đổi ngược lại để chắc chữ ký đúng định dạng base64.
    if (signature.toString('base64') !== envelope.signature) throw new Error('signature is not base64');
    const padding = crypto.constants.RSA_PKCS1_PADDING;
    if (!crypto.verify('sha256', Buffer.from(envelope.manifest), { key, padding }, signature)) {
        throw new Error('invalid signature for this company and version');
    }
    return { manifest, envelope };
}

// Đọc khóa công khai RSA từ 3072 bit; trả về khóa và mã nhận diện (SHA-256 của khóa).
// Được gọi bởi: validateEnterpriseEnvelope
function readPublicKey(pem) {
    const block = /-----BEGIN PUBLIC KEY-----([A-Za-z0-9+/=\s]+)-----END PUBLIC KEY-----/.exec(pem);
    if (!block) throw new Error('public key required');
    const der = Buffer.from(block[1], 'base64');
    let key;
    try { key = crypto.createPublicKey({ key: der, format: 'der', type: 'spki' }); }
    catch { throw new Error('invalid public key'); }
    const details = key.asymmetricKeyDetails;
    if (key.asymmetricKeyType !== 'rsa' || details.modulusLength < 3072 || details.publicExponent !== 65537n) {
        throw new Error('RSA 3072 public key required');
    }
    return { key, fingerprint: sha256(der) };
}

// Khóa chưa bị thu hồi và không thuộc người khác; lần ký đầu tiên thì lưu lại chủ của khóa.
// Được gọi bởi: CommitEnterpriseOperation
async function bindCredential(stub, manifest, envelope) {
    const fingerprint = manifest.credential_fingerprint;
    if (await readState(stub, 'REVOKED_' + fingerprint)) throw new Error('signing key revoked on the ledger');
    const owner = {
        Owner: envelope.credential_owner,
        Company: envelope.credential_company,
        PublicKey: envelope.public_key_pem,
    };
    const stored = await readState(stub, 'CREDENTIAL_' + fingerprint);
    if (!stored) {
        await stub.putState('CREDENTIAL_' + fingerprint, Buffer.from(JSON.stringify(owner)));
        return;
    }
    // So từng mục chứ không so cả chuỗi: bản ghi cũ do chaincode Go tạo ra.
    const saved = JSON.parse(stored);
    if (Object.keys(owner).some(field => saved[field] !== owner[field])) {
        throw new Error('public key already belongs to another company or user');
    }
}

// ========================================================================================
// 3. THU HỒI KHÓA KÝ
// ========================================================================================

// Đánh dấu khóa bị thu hồi vĩnh viễn, lưu kèm mã giao dịch thu hồi. Thu hồi lại không đổi gì.
// Được gọi bởi: POST /enterprise/credentials/revoke (server.js)
async function RevokeEnterpriseCredential(stub, fingerprint) {
    requireEnterpriseGateway(stub);
    if (!matches(fingerprint, SHA256_HEX)) throw new Error('invalid credential fingerprint');
    const key = 'REVOKED_' + fingerprint;
    if (!await readState(stub, key)) await stub.putState(key, Buffer.from(stub.getTxID()));
    return '';
}

// ========================================================================================
// 4. CHỈ ĐỌC, KHÔNG GHI
// ========================================================================================

// Đọc một yêu cầu đã ghi. Gateway dựa vào chữ "does not exist" để biết là chưa ghi.
// Được gọi bởi: enterpriseRecord (server.js)
async function GetEnterpriseOperation(stub, operationId) {
    requireEnterpriseGateway(stub);
    const record = await readState(stub, 'OP_' + operationId);
    if (!record) throw new Error('enterprise operation does not exist');
    return record;
}

// Mã giao dịch đã thu hồi khóa, hoặc chuỗi rỗng nếu chưa thu hồi.
// Được gọi bởi: POST /enterprise/credentials/revoke (server.js)
async function GetEnterpriseCredentialRevocation(stub, fingerprint) {
    requireEnterpriseGateway(stub);
    return readState(stub, 'REVOKED_' + fingerprint);
}

// Đọc thử ledger để biết chaincode còn hoạt động không.
// Được gọi bởi: GET /health (server.js)
async function HashExists(stub, key) {
    return String(Boolean(await readState(stub, key)));
}

// ========================================================================================
// 5. HÀM PHỤ
// ========================================================================================

// Đọc một giá trị trên ledger dưới dạng chuỗi; chưa có thì trả về chuỗi rỗng.
// Được gọi bởi: các hàm ghi và đọc ở trên
async function readState(stub, key) {
    return Buffer.from(await stub.getState(key)).toString();
}

// Mã băm SHA-256 dạng hex.
// Được gọi bởi: CommitEnterpriseOperation, readPublicKey
function sha256(data) {
    return crypto.createHash('sha256').update(data).digest('hex');
}

// Đọc chuỗi JSON thành object; không đúng thì báo lỗi.
// Được gọi bởi: validateEnterpriseEnvelope
function parseObject(text, name) {
    let value;
    try { value = JSON.parse(text); } catch { value = null; }
    if (typeof text !== 'string' || typeof value !== 'object' || value === null || Array.isArray(value)) {
        throw new Error(`${name} is not a JSON object`);
    }
    return value;
}

// Có phải số nguyên dương không (mã công ty, hợp đồng, người dùng...).
// Được gọi bởi: validateEnterpriseEnvelope
function isId(value) {
    return Number.isSafeInteger(value) && value > 0;
}

// Có phải chuỗi đúng mẫu không. Phải xét kiểu trước, vì regex của JavaScript tự đổi mảng thành chuỗi.
// Được gọi bởi: validateEnterpriseEnvelope, RevokeEnterpriseCredential
function matches(value, pattern) {
    return typeof value === 'string' && pattern.test(value);
}

module.exports = {
    CommitEnterpriseOperation,
    GetEnterpriseOperation,
    RevokeEnterpriseCredential,
    GetEnterpriseCredentialRevocation,
    HashExists,
};
