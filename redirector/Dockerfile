# Build stage: a static binary (CGO off, so it needs no libc), without local paths
# (-trimpath) or symbol tables (-s -w) for a smaller, reproducible artifact.
FROM golang:1.24-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY *.go ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags "-s -w" -o /out/redirector .

# Runtime: distroless static, nonroot variant. No shell, package manager or libc: the image
# is the binary plus CA certificates and tzdata, running as an unprivileged user.
FROM gcr.io/distroless/static-debian12:nonroot
COPY --from=build /out/redirector /redirector
USER nonroot:nonroot
EXPOSE 8080
# No curl or shell here, so the binary probes its own /healthz (exec form, no shell needed).
HEALTHCHECK --interval=5s --timeout=3s --start-period=5s --retries=3 CMD ["/redirector", "-healthcheck"]
ENTRYPOINT ["/redirector"]
