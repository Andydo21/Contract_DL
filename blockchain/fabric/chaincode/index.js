// Khởi động chaincode và chuyển mỗi lời gọi của Fabric tới đúng hàm trong enterprise.js.
'use strict';

const shim = require('fabric-shim');
const functions = new Map(Object.entries(require('./enterprise')));

// Lớp mà Fabric gọi vào; tên Init và Invoke do Fabric quy định.
class ContractVerify {
    // Fabric gọi khi khởi tạo chaincode; hệ thống không cần làm gì.
    async Init() {
        return shim.success();
    }

    // Fabric gọi cho mọi giao dịch. Hàm báo lỗi thì giao dịch bị từ chối và không ghi gì lên ledger.
    async Invoke(stub) {
        const { fcn, params } = stub.getFunctionAndParameters();
        try {
            const run = functions.get(fcn);
            if (!run) throw new Error(`Function ${fcn} not found`);
            if (params.length !== 1) throw new Error(`Function ${fcn} expects 1 parameter, received ${params.length}`);
            return shim.success(Buffer.from(await run(stub, params[0])));
        } catch (error) {
            return shim.error(error.message); // phải là chuỗi; truyền Buffer thì lời gọi bị treo
        }
    }
}

module.exports = ContractVerify;

if (require.main === module) {
    const ccid = process.env.CHAINCODE_ID;
    const address = process.env.CHAINCODE_SERVER_ADDRESS;
    shim.server(new ContractVerify(), { ccid, address }).start()
        .then(() => console.log(`Chaincode ${ccid} listening on ${address}`))
        .catch(error => { console.error(error); process.exit(1); });
}
