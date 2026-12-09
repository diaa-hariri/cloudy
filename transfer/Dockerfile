# cloudy-transfer: static Go binary on an empty base image (no shell, no package manager).
FROM golang:1.27.4-bookworm@sha256:ce59b41415e2524ae99926fe1f37ce48ba8c194dcbd2a56a65436cdcefa2bd34 AS build
WORKDIR /src
ENV CGO_ENABLED=0 GOTOOLCHAIN=local GOFLAGS=-buildvcs=false
COPY go.mod go.sum ./
RUN go mod download && go mod verify
COPY cmd ./cmd
COPY internal ./internal
RUN go build -trimpath -ldflags="-s -w" -o /out/cloudy-transfer ./cmd/cloudy-transfer

FROM scratch
COPY --from=build /out/cloudy-transfer /cloudy-transfer
# Owner of the dedicated storage directory on the host (uid 1000).
USER 1000:1000
EXPOSE 8080 8081
ENTRYPOINT ["/cloudy-transfer"]
CMD ["serve"]
