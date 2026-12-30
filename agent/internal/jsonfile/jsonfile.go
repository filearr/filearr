// Package jsonfile reads the JSON files a person or an install script may have
// written by hand: the sidecar and scan.json.
package jsonfile

import (
	"bytes"
	"encoding/json"
)

// Unmarshal is json.Unmarshal for a file's contents. It skips a UTF-8
// byte-order mark, which Windows PowerShell 5 and some editors put at the start
// of a file and encoding/json refuses.
func Unmarshal(buf []byte, v any) error {
	return json.Unmarshal(bytes.TrimPrefix(buf, []byte("\xef\xbb\xbf")), v)
}
