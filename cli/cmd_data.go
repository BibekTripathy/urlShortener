package main

import (
	"encoding/csv"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"text/tabwriter"
)

func setupStats(a *app, fs *flag.FlagSet) {
	lf = linkFlags{}
	fs.StringVar(&lf.days, "days", "7", "window: 7, 30 or 90 days")
	fs.IntVar(&lf.domain, "domain", 0, "numeric domain id")
}

func setupQR(a *app, fs *flag.FlagSet) {
	lf = linkFlags{}
	fs.StringVar(&lf.out, "out", "", "file to write (required; - for stdout)")
	fs.IntVar(&lf.size, "size", 0, "image size in pixels (64-2048; server default 256)")
	fs.StringVar(&lf.format, "format", "", "svg or png (default: from the file extension, else svg)")
	fs.IntVar(&lf.domain, "domain", 0, "numeric domain id")
}

func setupExport(a *app, fs *flag.FlagSet) {
	lf = linkFlags{}
	fs.StringVar(&lf.out, "out", "", "file to write (default: stdout)")
}

type bucket struct {
	Name  string `json:"name"`
	Count int    `json:"count"`
}

func runStats(a *app, fs *flag.FlagSet, args []string) error {
	pos, err := parseArgs(fs, args, 1, 1)
	if err != nil {
		return err
	}
	switch lf.days {
	case "7", "30", "90":
	default:
		return usageErrorf("--days must be 7, 30 or 90")
	}
	r, err := a.requireAuth()
	if err != nil {
		return err
	}
	q := domainQuery(lf.domain)
	q.Set("days", lf.days)
	raw, err := a.newClient(r).Do("GET", "/api/v1/links/"+url.PathEscape(pos[0])+"/stats", q, nil)
	if err != nil {
		return err
	}
	if a.json {
		a.printRaw(raw)
		return nil
	}
	var s struct {
		Code  string `json:"code"`
		Days  int    `json:"days"`
		Total int    `json:"total"`
		Bots  int    `json:"bots"`
		ByDay []struct {
			Date  string `json:"date"`
			Count int    `json:"count"`
		} `json:"by_day"`
		Referrers []bucket `json:"referrers"`
		Devices   []bucket `json:"devices"`
		Browsers  []bucket `json:"browsers"`
		OS        []bucket `json:"os"`
		Sources   []bucket `json:"sources"`
	}
	if err := json.Unmarshal(raw, &s); err != nil {
		return fmt.Errorf("unexpected response: %w", err)
	}
	w := a.io.Stdout
	fmt.Fprintf(w, "%s: %d human clicks in the last %d days (%d bot clicks excluded)\n", s.Code, s.Total, s.Days, s.Bots)
	tw := tabwriter.NewWriter(w, 0, 0, 2, ' ', 0)
	fmt.Fprintln(tw, "\nDATE\tCLICKS")
	for _, d := range s.ByDay {
		fmt.Fprintf(tw, "%s\t%d\n", d.Date, d.Count)
	}
	tw.Flush()
	for _, sec := range []struct {
		title string
		rows  []bucket
	}{{"REFERRERS", s.Referrers}, {"DEVICES", s.Devices}, {"BROWSERS", s.Browsers}, {"OS", s.OS}, {"SOURCES", s.Sources}} {
		if len(sec.rows) == 0 {
			continue
		}
		tw := tabwriter.NewWriter(w, 0, 0, 2, ' ', 0)
		fmt.Fprintf(tw, "\n%s\tCLICKS\n", sec.title)
		for _, b := range sec.rows {
			fmt.Fprintf(tw, "%s\t%d\n", b.Name, b.Count)
		}
		tw.Flush()
	}
	return nil
}

func runQR(a *app, fs *flag.FlagSet, args []string) error {
	pos, err := parseArgs(fs, args, 1, 1)
	if err != nil {
		return err
	}
	if lf.out == "" {
		// Raw image bytes on a terminal are useless and can garble it.
		return usageErrorf("--out FILE is required (use - for stdout)")
	}
	format := strings.ToLower(lf.format)
	if format == "" {
		format = "svg"
		if strings.EqualFold(filepath.Ext(lf.out), ".png") {
			format = "png"
		}
	}
	if format != "svg" && format != "png" {
		return usageErrorf("--format must be svg or png")
	}
	if lf.size != 0 && (lf.size < 64 || lf.size > 2048) {
		return usageErrorf("--size must be between 64 and 2048")
	}
	r, err := a.requireAuth()
	if err != nil {
		return err
	}
	q := domainQuery(lf.domain)
	q.Set("format", format)
	if lf.size != 0 {
		q.Set("size", strconv.Itoa(lf.size))
	}
	raw, err := a.newClient(r).Do("GET", "/api/v1/links/"+url.PathEscape(pos[0])+"/qr", q, nil)
	if err != nil {
		return err
	}
	if lf.out == "-" {
		_, err := a.io.Stdout.Write(raw)
		return err
	}
	if err := os.WriteFile(lf.out, raw, 0o644); err != nil {
		return err
	}
	if a.json {
		a.printJSON(map[string]any{"file": lf.out, "format": format, "bytes": len(raw)})
	} else {
		fmt.Fprintf(a.io.Stdout, "Wrote %s (%d bytes)\n", lf.out, len(raw))
	}
	return nil
}

func runExport(a *app, fs *flag.FlagSet, args []string) error {
	if _, err := parseArgs(fs, args, 0, 0); err != nil {
		return err
	}
	r, err := a.requireAuth()
	if err != nil {
		return err
	}
	var f *os.File
	n, err := a.newClient(r).Stream("/api/v1/links/export.csv", nil, func() (io.Writer, error) {
		if lf.out == "" {
			return a.io.Stdout, nil
		}
		var err error
		f, err = os.Create(lf.out) // opened after the 2xx, so a 401 leaves no empty file
		return f, err
	})
	if f != nil {
		if cerr := f.Close(); err == nil {
			err = cerr
		}
	}
	if err != nil {
		return err
	}
	if lf.out != "" {
		if a.json {
			a.printJSON(map[string]any{"file": lf.out, "bytes": n})
		} else {
			fmt.Fprintf(a.io.Stdout, "Wrote %s (%d bytes)\n", lf.out, n)
		}
	}
	// Without --out the CSV itself is the output, even with --json: a JSON envelope around
	// a CSV stream would defeat piping it into a spreadsheet tool.
	return nil
}

// ---- bulk ------------------------------------------------------------------------------

const bulkChunk = 100 // the server's per-request maximum (BULK_MAX)

// bulkColumns are the accepted CSV header names; each maps onto a LinkCreate field.
var bulkColumns = map[string]string{
	"url": "url", "alias": "alias", "expires_in_days": "expires_in_days", "expires_in": "expires_in_days",
	"max_clicks": "max_clicks", "domain_id": "domain_id", "domain": "domain_id", "password": "password",
}

// bulkRow is one parsed CSV row; Err is set for rows rejected locally.
type bulkRow struct {
	Line int // 1-based line in the file (the header is line 1)
	Item map[string]any
	Err  string
}

// parseBulkCSV turns the file into request items. A bad row does not abort the batch: it is
// reported with its line number and the good rows still go out, mirroring how the server
// treats each item of a bulk request (a bad item fails alone).
func parseBulkCSV(r io.Reader, defaultDomain int) ([]bulkRow, error) {
	cr := csv.NewReader(r)
	cr.FieldsPerRecord = -1 // ragged rows are reported per row, not as a fatal error
	cr.TrimLeadingSpace = true
	header, err := cr.Read()
	if err != nil {
		return nil, usageErrorf("the CSV file is empty or unreadable")
	}
	header[0] = strings.TrimPrefix(header[0], "\xef\xbb\xbf") // BOM from spreadsheet exports
	cols := make([]string, len(header))
	hasURL := false
	for i, h := range header {
		field, ok := bulkColumns[strings.ToLower(strings.TrimSpace(h))]
		if !ok {
			return nil, usageErrorf("unknown CSV column %q (allowed: url, alias, expires_in_days, max_clicks, domain_id, password)", h)
		}
		cols[i] = field
		hasURL = hasURL || field == "url"
	}
	if !hasURL {
		return nil, usageErrorf("the CSV needs a header row with a url column")
	}
	var rows []bulkRow
	for {
		rec, err := cr.Read()
		if err == io.EOF {
			break
		}
		line, _ := cr.FieldPos(0)
		row := bulkRow{Line: line, Item: map[string]any{}}
		if err != nil {
			row.Err = err.Error()
			rows = append(rows, row)
			continue
		}
		if len(rec) == 1 && strings.TrimSpace(rec[0]) == "" {
			continue // blank line
		}
		if len(rec) > len(cols) {
			row.Err = fmt.Sprintf("%d fields but the header has %d", len(rec), len(cols))
			rows = append(rows, row)
			continue
		}
		for i, cell := range rec {
			cell = strings.TrimSpace(cell)
			if cell == "" {
				continue
			}
			switch cols[i] {
			case "expires_in_days", "max_clicks", "domain_id":
				n, err := strconv.Atoi(cell)
				if err != nil || n < 1 {
					row.Err = fmt.Sprintf("%s must be a positive whole number, got %q", cols[i], cell)
				} else {
					row.Item[cols[i]] = n
				}
			default:
				row.Item[cols[i]] = cell
			}
		}
		if row.Err == "" {
			if _, ok := row.Item["url"]; !ok {
				row.Err = "url is empty"
			}
		}
		if _, ok := row.Item["domain_id"]; !ok && defaultDomain > 0 {
			row.Item["domain_id"] = defaultDomain
		}
		rows = append(rows, row)
	}
	if len(rows) == 0 {
		return nil, usageErrorf("the CSV has a header but no rows")
	}
	return rows, nil
}

type bulkReport struct {
	Line  int    `json:"line"`
	OK    bool   `json:"ok"`
	Code  string `json:"code,omitempty"`
	Short string `json:"short_url,omitempty"`
	Error string `json:"error,omitempty"`
	URL   string `json:"url,omitempty"`
}

func runBulk(a *app, fs *flag.FlagSet, args []string) error {
	pos, err := parseArgs(fs, args, 1, 1)
	if err != nil {
		return err
	}
	f, err := os.Open(pos[0])
	if err != nil {
		return usageErrorf("cannot open %s: %v", pos[0], err)
	}
	rows, err := parseBulkCSV(f, lf.domain)
	f.Close()
	if err != nil {
		return err
	}
	r, err := a.requireAuth()
	if err != nil {
		return err
	}
	c := a.newClient(r)
	reports := make([]bulkReport, len(rows))
	var sendIdx []int // rows that passed local validation
	for i, row := range rows {
		reports[i] = bulkReport{Line: row.Line}
		if s, _ := row.Item["url"].(string); s != "" {
			reports[i].URL = s
		}
		if row.Err != "" {
			reports[i].Error = row.Err
		} else {
			sendIdx = append(sendIdx, i)
		}
	}
	for start := 0; start < len(sendIdx); start += bulkChunk {
		end := min(start+bulkChunk, len(sendIdx))
		items := make([]map[string]any, 0, end-start)
		for _, i := range sendIdx[start:end] {
			items = append(items, rows[i].Item)
		}
		raw, err := c.Do("POST", "/api/v1/links/bulk", nil, map[string]any{"items": items})
		if err != nil {
			printBulk(a, reports)
			return err
		}
		var resp struct {
			Results []struct {
				Index int   `json:"index"`
				OK    bool  `json:"ok"`
				Link  *Link `json:"link"`
				Error *struct {
					Status int    `json:"status"`
					Detail string `json:"detail"`
				} `json:"error"`
			} `json:"results"`
		}
		if err := json.Unmarshal(raw, &resp); err != nil {
			return fmt.Errorf("unexpected response: %w", err)
		}
		for _, res := range resp.Results {
			if res.Index < 0 || res.Index >= end-start {
				continue
			}
			rep := &reports[sendIdx[start+res.Index]]
			switch {
			case res.OK && res.Link != nil:
				rep.OK, rep.Code, rep.Short = true, res.Link.Code, res.Link.ShortURL
			case res.Error != nil:
				rep.Error = fmt.Sprintf("%d: %s", res.Error.Status, res.Error.Detail)
			default:
				rep.Error = "no result from the server"
			}
		}
	}
	failed := printBulk(a, reports)
	if failed > 0 {
		return &failedRowsError{failed: failed}
	}
	return nil
}

func printBulk(a *app, reports []bulkReport) (failed int) {
	for _, r := range reports {
		if !r.OK {
			failed++
		}
	}
	if a.json {
		a.printJSON(map[string]any{"results": reports, "created": len(reports) - failed, "failed": failed})
		return failed
	}
	tw := tabwriter.NewWriter(a.io.Stdout, 0, 0, 2, ' ', 0)
	fmt.Fprintln(tw, "LINE\tRESULT\tDETAIL")
	for _, r := range reports {
		if r.OK {
			fmt.Fprintf(tw, "%d\tok\t%s\n", r.Line, r.Short)
		} else {
			fmt.Fprintf(tw, "%d\tFAILED\t%s\n", r.Line, r.Error)
		}
	}
	tw.Flush()
	fmt.Fprintf(a.io.Stdout, "\n%d created, %d failed\n", len(reports)-failed, failed)
	return failed
}
