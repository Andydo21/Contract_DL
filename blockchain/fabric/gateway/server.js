// Fabric Gateway: cầu nối REST giữa web và mạng Hyperledger Fabric.
// Web gọi /enterprise/...; file này gọi chaincode rồi trả về mã giao dịch, số khối và mã khối.
const express = require('express');
const grpc = require('@grpc/grpc-js');
const { connect, signers } = require('@hyperledger/fabric-gateway');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

const app = express();
app.use(express.json());
// Chặn request không có token nội bộ; /health thì mở. API cũ ngoài /enterprise/ đã bỏ (410).
app.use((req, res, next) => {
    if (req.path === '/health') return next();
    const expected = process.env.FABRIC_GATEWAY_TOKEN || '';
    const supplied = req.get('X-Contract-Gateway-Token') || '';
    if (!expected || Buffer.byteLength(expected) !== Buffer.byteLength(supplied) ||
        !crypto.timingSafeEqual(Buffer.from(expected), Buffer.from(supplied))) {
        return res.status(401).json({ error: 'Service authentication required' });
    }
    if (!req.path.startsWith('/enterprise/')) return res.status(410).json({ error: 'Legacy unsigned API retired' });
    next();
});

const PORT = process.env.PORT || 5000;

// Khóa và chứng thư để kết nối Fabric
const mspRoot = path.resolve(__dirname, '..', 'crypto-config', 'peerOrganizations', 'org1.example.com');
const certPath = path.join(mspRoot, 'users', 'User1@org1.example.com', 'msp', 'signcerts', 'User1@org1.example.com-cert.pem');
const keyDirectoryPath = path.join(mspRoot, 'users', 'User1@org1.example.com', 'msp', 'keystore');
const tlsCertPath = path.join(mspRoot, 'peers', 'peer0.org1.example.com', 'tls', 'ca.crt');

const peerEndpoint = process.env.PEER_ENDPOINT || 'localhost:7051';
const channelName = process.env.CHANNEL_NAME || 'contracts-channel';
const chaincodeName = process.env.CHAINCODE_NAME || 'ContractVerifyChaincode';

// ========================================================================================
// KẾT NỐI FABRIC
// ========================================================================================

let gateway;
let client;
let network;
let contract;

// Chứng thư của tài khoản ứng dụng (User1 thuộc Org1MSP).
// Được gọi bởi: initGateway
async function getIdentity() {
    const credentials = fs.readFileSync(certPath);
    return { mspId: 'Org1MSP', credentials };
}

// Bộ ký giao dịch bằng khóa bí mật của tài khoản ứng dụng.
// Được gọi bởi: initGateway
async function getSigner() {
    const files = fs.readdirSync(keyDirectoryPath);
    const keyPath = path.join(keyDirectoryPath, files[0]);
    const privateKeyPem = fs.readFileSync(keyPath);
    const privateKey = crypto.createPrivateKey(privateKeyPem);
    return signers.newPrivateKeySigner(privateKey);
}

// Mở kết nối tới peer, channel và chaincode khi khởi động.
// Được gọi bởi: lúc nạp file
async function initGateway() {
    try {
        console.log('Initializing Fabric Gateway...');
        const tlsCACert = fs.readFileSync(tlsCertPath);
        const credentials = grpc.credentials.createSsl(tlsCACert);
        
        client = new grpc.Client(peerEndpoint, credentials, {
            'grpc.ssl_target_name_override': 'peer0.org1.example.com'
        });

        gateway = connect({
            client,
            identity: await getIdentity(),
            signer: await getSigner(),
            evaluateOptions: () => ({ deadline: Date.now() + 5000 }),
            submitOptions: () => ({ deadline: Date.now() + 5000 }),
            commitStatusOptions: () => ({ deadline: Date.now() + 60000 }),
        });

        network = gateway.getNetwork(channelName);
        contract = network.getContract(chaincodeName);
        console.log('Fabric Gateway connected successfully.');
    } catch (error) {
        console.error('Failed to initialize Fabric Gateway:', error);
    }
}

// ========================================================================================
// TÍNH MÃ KHỐI (Fabric không trả sẵn mã băm của khối)
// ========================================================================================

// Đọc một số nguyên kiểu varint của protobuf bắt đầu tại offset.
// Được gọi bởi: parseBlockBytes
function readVarint(bytes, offset) {
    let value = 0n;
    let shift = 0n;
    while (true) {
        const b = bytes[offset++];
        value |= BigInt(b & 0x7f) << shift;
        if (!(b & 0x80)) return { value, offset };
        shift += 7n;
    }
}

// Lấy số khối, mã băm khối trước và mã băm dữ liệu từ phần đầu (header) của một khối Fabric.
// Được gọi bởi: getBlockInfoByTxId
function parseBlockBytes(blockBytes) {
    if (blockBytes[0] !== 0x0a) {
        throw new Error('Invalid block protobuf: expected field 1 (header) tag 0x0a');
    }
    const header = readVarint(blockBytes, 1);
    let offset = header.offset;
    const headerEnd = offset + Number(header.value);
    let number = 0n;
    let previousHash = null;
    let dataHash = null;

    while (offset < headerEnd) {
        const tag = blockBytes[offset++];
        const fieldNum = tag >> 3;
        const wireType = tag & 0x07;

        if (wireType === 0) {
            const field = readVarint(blockBytes, offset);
            offset = field.offset;
            if (fieldNum === 1) number = field.value;
        } else if (wireType === 2) {
            const length = readVarint(blockBytes, offset);
            const end = length.offset + Number(length.value);
            const content = blockBytes.subarray(length.offset, end);
            offset = end;
            if (fieldNum === 2) previousHash = content;
            if (fieldNum === 3) dataHash = content;
        } else if (wireType === 1) {
            offset += 8;
        } else if (wireType === 5) {
            offset += 4;
        } else {
            throw new Error(`Unsupported wire type ${wireType}`);
        }
    }

    return { number, previousHash, dataHash };
}

// Ghép phần đầu khối theo định dạng ASN.1 DER, đúng cách Fabric dùng để tính mã băm khối.
// Được gọi bởi: getBlockInfoByTxId
function encodeBlockHeader(number, previousHash, dataHash) {
    let numHex = BigInt(number).toString(16);
    if (numHex.length % 2 !== 0) numHex = '0' + numHex;
    let numBuf = Buffer.from(numHex, 'hex');
    if (numBuf[0] & 0x80) {
        numBuf = Buffer.concat([Buffer.from([0x00]), numBuf]);
    }
    const intTag = Buffer.from([0x02, numBuf.length]);
    const intEncoded = Buffer.concat([intTag, numBuf]);

    const prevHashBuf = Buffer.isBuffer(previousHash) ? previousHash : Buffer.from(previousHash, 'hex');
    const prevHashTag = Buffer.from([0x04, prevHashBuf.length]);
    const prevHashEncoded = Buffer.concat([prevHashTag, prevHashBuf]);

    const dataHashBuf = Buffer.isBuffer(dataHash) ? dataHash : Buffer.from(dataHash, 'hex');
    const dataHashTag = Buffer.from([0x04, dataHashBuf.length]);
    const dataHashEncoded = Buffer.concat([dataHashTag, dataHashBuf]);

    const body = Buffer.concat([intEncoded, prevHashEncoded, dataHashEncoded]);
    
    let lenBuf;
    if (body.length < 128) {
        lenBuf = Buffer.from([body.length]);
    } else {
        let lenHex = body.length.toString(16);
        if (lenHex.length % 2 !== 0) lenHex = '0' + lenHex;
        const lenBytes = Buffer.from(lenHex, 'hex');
        lenBuf = Buffer.concat([Buffer.from([0x80 | lenBytes.length]), lenBytes]);
    }

    return Buffer.concat([Buffer.from([0x30]), lenBuf, body]);
}

// Số khối và mã băm của khối chứa giao dịch này.
// Được gọi bởi: enterpriseRecord
async function getBlockInfoByTxId(txId) {
    const qsccContract = network.getContract('qscc');
    const blockBytes = await qsccContract.evaluateTransaction('GetBlockByTxID', channelName, txId);
    const parsed = parseBlockBytes(blockBytes);
    const headerEncoded = encodeBlockHeader(parsed.number, parsed.previousHash, parsed.dataHash);
    const blockHash = crypto.createHash('sha256').update(headerEncoded).digest('hex');
    return {
        blockNumber: Number(parsed.number),
        blockHash: blockHash
    };
}

// ========================================================================================
// KIỂM TRA SỨC KHỎE
// ========================================================================================

// Gọi thử chaincode để biết Fabric còn hoạt động không.
// Được gọi bởi: health_check của blockchain_service
app.get('/health', async (req, res) => {
    try {
        if (!contract) throw new Error('Fabric Gateway not initialized');
        await contract.evaluateTransaction('HashExists', '__health_check__');
        res.json({ status: 'healthy', channel: channelName, chaincode: chaincodeName });
    } catch (error) {
        res.status(503).json({ status: 'disconnected', error: error.message });
    }
});

// ========================================================================================
// ĐỌC VÀ GHI YÊU CẦU LEDGER
// ========================================================================================

// Lý do chaincode từ chối giao dịch (dữ liệu sai, gửi lại cũng vô ích), hoặc null khi lỗi do mạng
// (peer, orderer, quá giờ: có thể thử lại).
// Được gọi bởi: các API /enterprise/ bên dưới
function chaincodeMessage(error) {
    const texts = [error.message, ...(error.details || []).map(detail => detail.message)].filter(Boolean);
    const hit = texts.find(text => text.includes('chaincode response'));
    return hit ? hit.replace(/^.*chaincode response \d+,\s*/, '') : null;
}

// Đọc một yêu cầu đã ghi trên Fabric, kèm số khối và mã khối.
// Được gọi bởi: GET /enterprise/operations/:id, POST /enterprise/commit
async function enterpriseRecord(id) {
    const bytes = await contract.evaluateTransaction('GetEnterpriseOperation', id);
    const record = JSON.parse(Buffer.from(bytes).toString());
    const block = await getBlockInfoByTxId(record.tx_id);
    return { ...record, block_number: block.blockNumber, block_hash: block.blockHash };
}

// Đọc một yêu cầu; chưa ghi thì trả 404.
// Được gọi bởi: ledger_service.process, ledger_operations_service (integrity, _verify_operation)
app.get('/enterprise/operations/:id', async (req, res) => {
    try {
        if (!contract) return res.status(503).json({ error: 'Gateway disconnected' });
        res.json(await enterpriseRecord(req.params.id));
    } catch (error) {
        const refused = chaincodeMessage(error) || error.message;
        res.status(refused.includes('does not exist') ? 404 : 503).json({ error: refused });
    }
});

// Ghi một yêu cầu đã ký lên Fabric; đã ghi rồi thì trả về bản ghi cũ.
// 400/409/422: dữ liệu bị từ chối, bên gọi không được gửi lại. 503: mạng chưa nhận được, thử lại sau.
// Được gọi bởi: ledger_service.commit
app.post('/enterprise/commit', async (req, res) => {
    try {
        if (!contract) return res.status(503).json({ error: 'Gateway disconnected' });
        const raw = req.body.payload;
        if (typeof raw !== 'string') return res.status(400).json({ error: 'Payload string required' });
        let manifest;
        try { manifest = JSON.parse(JSON.parse(raw).manifest); }
        catch (error) { return res.status(400).json({ error: 'Payload is not a ledger envelope' }); }
        let existing;
        try { existing = await enterpriseRecord(String(manifest.operation_id)); }
        catch (error) { if (!(chaincodeMessage(error) || error.message).includes('does not exist')) throw error; }
        if (existing) {
            if (existing.payload !== raw) return res.status(409).json({ error: 'Idempotency payload conflict' });
            return res.json(existing);
        }
        let commit;
        try { commit = await contract.submitAsync('CommitEnterpriseOperation', { arguments: [raw] }); }
        catch (error) {
            const refused = chaincodeMessage(error);
            if (refused) return res.status(422).json({ error: refused });
            throw error;
        }
        const status = await commit.getStatus();
        if (!status.successful) throw new Error('Transaction rejected: ' + status.code);
        res.json(await enterpriseRecord(manifest.operation_id));
    } catch (error) {
        res.status(503).json({ error: error.message });
    }
});

// ========================================================================================
// THU HỒI KHÓA KÝ
// ========================================================================================

// Ghi việc thu hồi khóa lên Fabric: từ đó chaincode từ chối mọi chữ ký mới của khóa này.
// Gọi lại thì trả về đúng giao dịch thu hồi đầu tiên.
// Được gọi bởi: ledger_service.revoke_pending
app.post('/enterprise/credentials/revoke', async (req, res) => {
    try {
        if (!contract) return res.status(503).json({ error: 'Gateway disconnected' });
        const fingerprint = req.body.fingerprint;
        if (typeof fingerprint !== 'string' || !/^[0-9a-f]{64}$/.test(fingerprint)) {
            return res.status(400).json({ error: 'Credential fingerprint required' });
        }
        const revokedBy = async () => Buffer.from(
            await contract.evaluateTransaction('GetEnterpriseCredentialRevocation', fingerprint)).toString();
        let txId = await revokedBy();
        if (!txId) {
            const commit = await contract.submitAsync('RevokeEnterpriseCredential', { arguments: [fingerprint] });
            const status = await commit.getStatus();
            if (!status.successful) throw new Error('Transaction rejected: ' + status.code);
            txId = await revokedBy();
        }
        res.json({ fingerprint, revoked: true, tx_id: txId });
    } catch (error) {
        const refused = chaincodeMessage(error);
        res.status(refused ? 422 : 503).json({ error: refused || error.message });
    }
});

initGateway().then(() => {
    app.listen(PORT, () => {
        console.log(`Fabric Gateway REST API listening on port ${PORT}`);
    });
});
