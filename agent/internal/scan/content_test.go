package scan

import (
	"context"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/filearr/filearr/agent/internal/index"
	"github.com/filearr/filearr/agent/internal/outbox"
)

// The cases mirror backend/tests for filearr.content_type; keep them in step.
func TestContentGroup(t *testing.T) {
	mpegTS := append([]byte{0x47, 0x40, 0x00, 0x10}, make([]byte, 184)...)
	for _, tc := range []struct {
		rel, head, ext, want string
	}{
		{"src/app.ts", "export const a = 1;\n", "video", "source-code"},
		{"rec/show.ts", string(mpegTS), "video", ""},
		{"src/empty.ts", "", "video", ""},
		{"src/empty.d.ts", "", "video", "source-code"},
		{"src/app.ts", "export const a = 1;\n", "source-code", ""}, // the operator moved .ts
		{"film.idx", "# VobSub index file, v7", "subtitle", ""},
		{"repo/pack.idx", "\xfftOc\x00\x00", "subtitle", "other"},
		{"web/_vti_cnf/logo.gif", "vti_encoding:SR|utf8", "raster-photo", "config-data"},
		{"web/logo.gif", "vti_encoding:SR|utf8", "raster-photo", ""},
		{"a.ts", "\xff\xfee\x00", "video", "source-code"},
	} {
		if got := contentGroup(tc.rel, []byte(tc.head), tc.ext); got != tc.want {
			t.Errorf("contentGroup(%q, %.12q, %q) = %q, want %q", tc.rel, tc.head, tc.ext, got, tc.want)
		}
	}
}

func openTestStore(t *testing.T) *index.Store {
	t.Helper()
	st, err := index.Open(filepath.Join(t.TempDir(), "index.db"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = st.Close() })
	return st
}

func wireText(t *testing.T, st *index.Store) string {
	t.Helper()
	rows, err := outbox.New(st.DB()).Unsent(context.Background(), 100)
	if err != nil {
		t.Fatal(err)
	}
	var b strings.Builder
	for _, r := range rows {
		b.WriteString(r.Payload + "\n")
	}
	return b.String()
}

func TestScanClassifiesTypeScriptByContentAndTellsCentral(t *testing.T) {
	root := t.TempDir()
	if err := os.WriteFile(filepath.Join(root, "app.ts"), []byte("export {};\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "a.txt"), []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	st := openTestStore(t)
	var extracted []string
	if _, err := Scan(context.Background(), st, Options{Root: root, Extract: func(_ context.Context, p, category string) *outbox.Extracted {
		extracted = append(extracted, filepath.Base(p)+"="+category)
		return nil
	}}); err != nil {
		t.Fatal(err)
	}
	if got := strings.Join(extracted, " "); !strings.Contains(got, "app.ts=") || strings.Contains(got, "app.ts=video") {
		t.Fatalf("extracted as %q", got)
	}
	sent := wireText(t, st)
	if strings.Count(sent, `"content_group"`) != 1 || !strings.Contains(sent, `"content_group":"source-code"`) {
		t.Fatalf("events: %s", sent)
	}
}

func TestScanDoesNotReadLinksOrPipes(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("needs a privilege to create links")
	}
	root := t.TempDir()
	if err := os.WriteFile(filepath.Join(root, "real.bin"), []byte("content"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("real.bin", filepath.Join(root, "link.bin")); err != nil {
		t.Fatal(err)
	}
	makePipe(t, filepath.Join(root, "pipe"))
	st := openTestStore(t)
	res, err := Scan(context.Background(), st, Options{Root: root})
	if err != nil {
		t.Fatal(err)
	}
	if res.Seen != 2 {
		t.Fatalf("seen %d, want the file and the link", res.Seen)
	}
	items, err := st.LoadItems(context.Background(), res.RootID)
	if err != nil {
		t.Fatal(err)
	}
	if items["link.bin"].QuickHash != "" || items["real.bin"].QuickHash == "" {
		t.Fatalf("hashes: link %q, file %q", items["link.bin"].QuickHash, items["real.bin"].QuickHash)
	}
	before := strings.Count(wireText(t, st), "\n")
	if _, err := Scan(context.Background(), st, Options{Root: root}); err != nil {
		t.Fatal(err)
	}
	if after := strings.Count(wireText(t, st), "\n"); after != before {
		t.Fatalf("an unchanged link was reported again (%d -> %d events)", before, after)
	}
}

func TestVanishedFilesLeaveTheIndexAfterAWeek(t *testing.T) {
	ctx := context.Background()
	root := t.TempDir()
	for _, n := range []string{"keep.bin", "gone.bin"} {
		if err := os.WriteFile(filepath.Join(root, n), []byte(n), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	st := openTestStore(t)
	scan := func() Result {
		t.Helper()
		res, err := Scan(ctx, st, Options{Root: root})
		if err != nil {
			t.Fatal(err)
		}
		return res
	}
	res := scan()
	// It was last touched long ago, but it has only just gone.
	old := time.Now().Add(-90 * 24 * time.Hour).UTC().Format(time.RFC3339Nano)
	if _, err := st.DB().Exec(`UPDATE items SET last_seen = ?`, old); err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(filepath.Join(root, "gone.bin")); err != nil {
		t.Fatal(err)
	}
	scan()
	items, _ := st.LoadItems(ctx, res.RootID)
	if items["gone.bin"] == nil || items["gone.bin"].Status != index.StatusMissing {
		t.Fatalf("just vanished: %+v", items["gone.bin"])
	}
	if _, err := st.DB().Exec(`UPDATE items SET last_seen = ? WHERE status = 'missing'`, old); err != nil {
		t.Fatal(err)
	}
	scan()
	items, _ = st.LoadItems(ctx, res.RootID)
	if items["gone.bin"] != nil || items["keep.bin"] == nil {
		t.Fatalf("after a week: %v", items)
	}
	if !strings.Contains(wireText(t, st), `"deleted"`) {
		t.Fatal("central was not told")
	}
}
