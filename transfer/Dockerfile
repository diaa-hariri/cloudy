# cloudy-transfer: static Go binary on an empty base image (no shell, no package manager).
FROM golang:1.27.5-bookworm@sha256:d4287285014a0f2664e06158c254c19ac707abbdc2120e66cf6a5b6b6d29ed8f AS build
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
