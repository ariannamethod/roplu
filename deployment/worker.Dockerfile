FROM node@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070
WORKDIR /opt/roplu
COPY --chmod=0444 LICENSE NOTICE /opt/roplu/
COPY --chmod=0444 src/roplu/worker.cjs /opt/roplu/worker.cjs
WORKDIR /tmp
USER 1000:1000
ENTRYPOINT ["node", "/opt/roplu/worker.cjs"]
