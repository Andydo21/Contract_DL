package main

import (
	"github.com/hyperledger/fabric-contract-api-go/contractapi"
)

// HashExists đọc thử ledger để biết chaincode còn hoạt động không.
// Được gọi bởi: GET /health (server.js).
func (s *SmartContract) HashExists(ctx contractapi.TransactionContextInterface, proofID string) (bool, error) {
	recordBytes, err := ctx.GetStub().GetState(proofID)
	if err != nil {
		return false, err
	}
	return recordBytes != nil, nil
}
