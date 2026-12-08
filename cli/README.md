# shrt, the command-line client

A static Go binary for the URL shortener's API (own module, one dependency: `golang.org/x/term`).

```bash
go build -o shrt .
./shrt auth login --base-url https://sho.rt
./shrt create https://example.com --alias launch
```

Install, commands, config, exit codes and the dependency justification are in the repository
README, section **Command-line tool (C)**. Tests: `go vet ./... && go test ./...`.
