# Chaincode Node.js, thư viện cài sẵn trong image. Sửa file .js hoặc package.json thì chạy:
#   docker compose build fabric-chaincode && docker compose up -d fabric-chaincode
FROM node:18-alpine
WORKDIR /opt/chaincode
COPY package.json package-lock.json ./
RUN npm ci --omit=dev
COPY index.js enterprise.js start.sh ./
ENTRYPOINT ["/bin/sh", "/opt/chaincode/start.sh"]
