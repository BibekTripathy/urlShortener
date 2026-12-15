package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"strconv"
	"text/tabwriter"
)

// Link mirrors the API's LinkOut (backend/app/schemas.py).
type Link struct {
	Code           string  `json:"code"`
	DomainID       int     `json:"domain_id"`
	Domain         string  `json:"domain"`
	ShortURL       string  `json:"short_url"`
	URL            string  `json:"url"`
	Clicks         int     `json:"clicks"`
	CreatedAt      string  `json:"created_at"`
	ExpiresAt      *string `json:"expires_at"`
	HasPassword    bool    `json:"has_password"`
	MaxClicks      *int    `json:"max_clicks"`
	Uses           int     `json:"uses"`
	Flagged        bool    `json:"flagged"`
	FlagReason     *string `json:"flag_reason"`
	Disabled       bool    `json:"disabled"`
	DisabledReason *string `json:"disabled_reason"`
}

// printRaw writes a server JSON body for --json mode. Passing the server's own object
// through (instead of re-encoding our struct) means fields added to the API later show up
// in scripts without a CLI release.
func (a *app) printRaw(raw []byte) {
	var buf bytes.Buffer
	if json.Indent(&buf, raw, "", "  ") != nil {
		buf.Reset()
		buf.Write(raw)
	}
	fmt.Fprintln(a.io.Stdout, buf.String())
}

func (a *app) printJSON(v any) {
	b, _ := json.MarshalIndent(v, "", "  ")
	fmt.Fprintln(a.io.Stdout, string(b))
}

func orDash(p *string) string {
	if p == nil || *p == "" {
		return "-"
	}
	return *p
}

func intOrDash(p *int) string {
	if p == nil {
		return "-"
	}
	return strconv.Itoa(*p)
}

func yesNo(b bool) string {
	if b {
		return "yes"
	}
	return "no"
}

func kv(w io.Writer, rows [][2]string) {
	tw := newTable(w)
	for _, r := range rows {
		fmt.Fprintf(tw, "%s:\t%s\n", r[0], r[1])
	}
	tw.Flush()
}

func printLink(w io.Writer, l Link) {
	rows := [][2]string{
		{"code", l.Code},
		{"short url", l.ShortURL},
		{"target", l.URL},
		{"domain id", strconv.Itoa(l.DomainID)},
		{"clicks", strconv.Itoa(l.Clicks)},
		{"created", l.CreatedAt},
		{"expires", orDash(l.ExpiresAt)},
		{"max clicks", intOrDash(l.MaxClicks)},
		{"password", yesNo(l.HasPassword)},
	}
	if l.Flagged {
		rows = append(rows, [2]string{"flagged", orDash(l.FlagReason)})
	}
	if l.Disabled {
		rows = append(rows, [2]string{"disabled", orDash(l.DisabledReason)})
	}
	kv(w, rows)
}

func printLinkTable(w io.Writer, links []Link) {
	tw := newTable(w)
	fmt.Fprintln(tw, "CODE\tSHORT URL\tCLICKS\tEXPIRES\tTARGET")
	for _, l := range links {
		fmt.Fprintf(tw, "%s\t%s\t%d\t%s\t%s\n", l.Code, l.ShortURL, l.Clicks, orDash(l.ExpiresAt), l.URL)
	}
	tw.Flush()
}

// newTable returns the tabwriter every table in the CLI uses.
func newTable(w io.Writer) *tabwriter.Writer {
	return tabwriter.NewWriter(w, 0, 0, 2, ' ', 0)
}

// decodeBody unmarshals a successful response body, wrapping failures as "unexpected response".
func decodeBody(raw []byte, v any) error {
	if err := json.Unmarshal(raw, v); err != nil {
		return fmt.Errorf("unexpected response: %w", err)
	}
	return nil
}
