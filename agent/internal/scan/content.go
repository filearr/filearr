package scan

import (
	"bytes"
	"io"
	"path"
	"strings"

	"github.com/filearr/filearr/agent/internal/fsread"
)

// Second look at files whose extension means two different things. Mirrors
// backend/filearr/content_type.py: keep the two in step. The extension alone
// decides nearly every file; for just these names the first bytes are read too,
// and only for a file that is new or changed, which is being hashed anyway.

const contentHeadBytes = 4096

// ambiguousExtensions maps an extension to the group it normally implies. Only
// that reading is second-guessed, so an operator who moved the extension to
// another group keeps their choice.
var ambiguousExtensions = map[string]string{"ts": "video", "mts": "video", "idx": "subtitle"}

func inFrontPageDir(rel string) bool {
	return strings.EqualFold(path.Base(path.Dir(rel)), "_vti_cnf")
}

// contentDecides reports whether the name alone is not enough for rel.
func contentDecides(rel string) bool {
	_, ok := ambiguousExtensions[fileExtension(path.Base(rel))]
	return ok || inFrontPageDir(rel)
}

// looksLikeText accepts any ASCII-compatible encoding, and UTF-16 with a mark.
func looksLikeText(head []byte) bool {
	if len(head) == 0 {
		return false
	}
	if bytes.HasPrefix(head, []byte{0xff, 0xfe}) || bytes.HasPrefix(head, []byte{0xfe, 0xff}) {
		return true
	}
	controls := 0
	for _, b := range head {
		if b == 0 {
			return false
		}
		if b < 0x20 && b != '\t' && b != '\n' && b != '\r' && b != '\f' && b != 0x1b {
			controls++
		}
	}
	return controls*50 < len(head)
}

// contentGroup returns the group the content says, or "" to keep the extension's.
func contentGroup(rel string, head []byte, extensionGroup string) string {
	if inFrontPageDir(rel) && bytes.HasPrefix(head, []byte("vti_encoding:")) {
		return "config-data" // FrontPage keeps a same-named text record per file
	}
	name := strings.ToLower(path.Base(rel))
	ext := fileExtension(name)
	if implied, ok := ambiguousExtensions[ext]; !ok || implied != extensionGroup {
		return ""
	}
	if ext == "idx" {
		if bytes.HasPrefix(bytes.TrimPrefix(head, []byte("\xef\xbb\xbf")), []byte("# VobSub index file")) {
			return ""
		}
		return "other"
	}
	if looksLikeText(head) || strings.HasSuffix(name, ".d.ts") || strings.HasSuffix(name, ".d.mts") {
		return "source-code"
	}
	return ""
}

// groupCategorizer is the part of the taxonomy needed to follow a corrected
// group to its category. Optional: a classifier without it keeps the extension's
// answer.
type groupCategorizer interface {
	CategoryOfGroup(group string) (category string, ok bool)
}

// refine corrects (category, group) from the file's first bytes where the name is
// ambiguous. Any failure to read keeps the extension's answer.
func refine(c Classifier, absPath, rel, category, group string) (string, string) {
	if !contentDecides(rel) {
		return category, group
	}
	gc, ok := c.(groupCategorizer)
	if !ok {
		return category, group
	}
	f, err := fsread.Open(absPath)
	if err != nil {
		return category, group
	}
	defer f.Close()
	head := make([]byte, contentHeadBytes)
	n, err := io.ReadFull(f, head)
	if err != nil && err != io.EOF && err != io.ErrUnexpectedEOF {
		return category, group
	}
	found := contentGroup(rel, head[:n], group)
	if cat, ok := gc.CategoryOfGroup(found); ok && found != "" {
		return cat, found
	}
	return category, group
}
