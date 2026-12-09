package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"
)

// Config is what `shrt auth login` persists.
type Config struct {
	APIKey  string `json:"api_key,omitempty"`
	BaseURL string `json:"base_url,omitempty"`
}

// configPath: $XDG_CONFIG_HOME/shrt/config.json, else the OS default (~/.config on Linux,
// %AppData% on Windows, ~/Library/Application Support on macOS).
func configPath(getenv func(string) string) (string, error) {
	dir := getenv("XDG_CONFIG_HOME")
	if dir == "" {
		d, err := os.UserConfigDir()
		if err != nil {
			return "", fmt.Errorf("cannot locate a config directory: %w", err)
		}
		dir = d
	}
	return filepath.Join(dir, "shrt", "config.json"), nil
}

func loadConfig(getenv func(string) string) (Config, error) {
	var c Config
	p, err := configPath(getenv)
	if err != nil {
		return c, err
	}
	b, err := os.ReadFile(p)
	if errors.Is(err, os.ErrNotExist) {
		return c, nil // not logged in yet
	}
	if err != nil {
		return c, err
	}
	if err := json.Unmarshal(b, &c); err != nil {
		return c, fmt.Errorf("%s is not valid JSON: %w", p, err)
	}
	return c, nil
}

// saveConfig writes the file 0600 in a 0700 directory. It writes a temp file in the same
// directory and renames it, so a crash never leaves a half-written (or, worse, briefly
// world-readable) config: the temp file is created 0600 from the start, never chmod-ed later.
func saveConfig(getenv func(string) string, c Config) error {
	p, err := configPath(getenv)
	if err != nil {
		return err
	}
	dir := filepath.Dir(p)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	b, err := json.MarshalIndent(c, "", "  ")
	if err != nil {
		return err
	}
	tmp, err := os.CreateTemp(dir, ".config-*") // CreateTemp makes the file 0600
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name()) // no-op after a successful rename
	if _, err := tmp.Write(append(b, '\n')); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	if err := os.Chmod(tmp.Name(), 0o600); err != nil { // explicit: Windows/odd umask
		return err
	}
	return os.Rename(tmp.Name(), p)
}

// resolved is the effective settings for one invocation.
type resolved struct {
	APIKey  string
	BaseURL string
}

// resolve applies the precedence: flag > environment > config file. (The key has no flag on
// purpose: argv ends up in shell history and in `ps`.)
func (a *app) resolve() (resolved, error) {
	cfg, err := loadConfig(a.io.Getenv)
	if err != nil {
		return resolved{}, err
	}
	r := resolved{APIKey: cfg.APIKey, BaseURL: cfg.BaseURL}
	if v := a.io.Getenv("SHRT_API_KEY"); v != "" {
		r.APIKey = strings.TrimSpace(v)
	}
	if v := a.io.Getenv("SHRT_BASE_URL"); v != "" {
		r.BaseURL = v
	}
	if a.baseURL != "" {
		r.BaseURL = a.baseURL
	}
	if r.BaseURL != "" {
		r.BaseURL, err = normalizeBase(r.BaseURL)
		if err != nil {
			return r, err
		}
	}
	return r, nil
}

func normalizeBase(raw string) (string, error) {
	u, err := url.Parse(strings.TrimSpace(raw))
	if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" {
		return "", usageErrorf("base URL must look like https://sho.rt (got %q)", raw)
	}
	return strings.TrimRight(u.String(), "/"), nil
}

// requireAuth is resolve() plus the checks every API command needs.
func (a *app) requireAuth() (resolved, error) {
	r, err := a.resolve()
	if err != nil {
		return r, err
	}
	if r.BaseURL == "" {
		return r, usageErrorf("no base URL: pass --base-url, set SHRT_BASE_URL, or run `shrt auth login --base-url URL`")
	}
	if r.APIKey == "" {
		return r, &AuthError{"not logged in: run `shrt auth login` or set SHRT_API_KEY"}
	}
	return r, nil
}
