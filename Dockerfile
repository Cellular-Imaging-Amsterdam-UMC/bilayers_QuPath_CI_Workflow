ARG QUPATH_IMAGE=local/qupath-ci-workflow:0.1.52
FROM ${QUPATH_IMAGE}
WORKDIR /opt/bilayers
COPY wrapper.py ./
COPY qupath_ci/ ./qupath_ci/
COPY --chmod=755 run.sh ./
ENTRYPOINT ["/opt/bilayers/run.sh"]
