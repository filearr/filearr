//go:build !windows

package main

import (
	"bytes"
	"context"
	"strings"
	"testing"
)

func TestTrayCommandElsewhere(t *testing.T) {
	root := buildRootCommand()
	root.Writer, root.ErrWriter = &bytes.Buffer{}, &bytes.Buffer{}
	err := root.Run(context.Background(), []string{"filearr-agent", "tray"})
	if err == nil || err.Error() != "tray: the tray icon is only available on Windows" {
		t.Errorf("got %v", err)
	}
}

func TestTrayCommandIsHiddenFromHelp(t *testing.T) {
	var out bytes.Buffer
	root := buildRootCommand()
	root.Writer = &out
	if err := root.Run(context.Background(), []string{"filearr-agent", "--help"}); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "uninstall") || strings.Contains(out.String(), "tray") {
		t.Errorf("help:\n%s", out.String())
	}
}
