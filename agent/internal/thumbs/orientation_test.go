package thumbs

import (
	"bytes"
	"encoding/binary"
	"image"
	"image/color"
	"image/jpeg"
	"testing"
)

// uprightCorners: which stored quadrant (R top-left, G top-right, B bottom-left,
// W bottom-right) shows up at the displayed TL, TR, BL, BR for each EXIF
// orientation. backend/tests/test_thumbnail_orientation.py holds the same table.
var uprightCorners = map[int]string{
	1: "RGBW", 2: "GRWB", 3: "WBGR", 4: "BWRG",
	5: "RBGW", 6: "BRWG", 7: "WGBR", 8: "GWRB",
}

func exifTIFF(order binary.ByteOrder, orientation uint16) []byte {
	var b bytes.Buffer
	if order == binary.LittleEndian {
		b.WriteString("II*\x00")
	} else {
		b.WriteString("MM\x00*")
	}
	w := func(v any) { _ = binary.Write(&b, order, v) }
	w(uint32(8))
	w(uint16(1))
	w([]uint16{orientationTag, 3})
	w(uint32(1))
	w([]uint16{orientation, 0})
	w(uint32(0))
	return b.Bytes()
}

func segment(marker byte, body []byte) []byte {
	n := len(body) + 2
	return append([]byte{0xFF, marker, byte(n >> 8), byte(n)}, body...)
}

// quadrantJPEG is a w x h JPEG whose header carries XMP first, then EXIF.
func quadrantJPEG(t *testing.T, w, h int, exif []byte) []byte {
	t.Helper()
	img := image.NewRGBA(image.Rect(0, 0, w, h))
	for y := range h {
		for x := range w {
			c := color.RGBA{255, 0, 0, 255}
			switch {
			case x >= w/2 && y >= h/2:
				c = color.RGBA{255, 255, 255, 255}
			case x >= w/2:
				c = color.RGBA{0, 255, 0, 255}
			case y >= h/2:
				c = color.RGBA{0, 0, 255, 255}
			}
			img.Set(x, y, c)
		}
	}
	var buf bytes.Buffer
	if err := jpeg.Encode(&buf, img, nil); err != nil {
		t.Fatal(err)
	}
	out := append([]byte{}, 0xFF, 0xD8)
	out = append(out, segment(0xE1, []byte("http://ns.adobe.com/xap/1.0/\x00<x/>"))...)
	if exif != nil {
		out = append(out, segment(0xE1, append([]byte("Exif\x00\x00"), exif...))...)
	}
	return append(out, buf.Bytes()[2:]...)
}

func quadrant(c color.Color) byte {
	r, g, b, _ := c.RGBA()
	hi := func(v uint32) bool { return v > 0x8000 }
	switch {
	case hi(r) && hi(g) && hi(b):
		return 'W'
	case hi(r):
		return 'R'
	case hi(g):
		return 'G'
	default:
		return 'B'
	}
}

func TestThumbnailIsUpright(t *testing.T) {
	for _, order := range []binary.ByteOrder{binary.LittleEndian, binary.BigEndian} {
		for o, want := range uprightCorners {
			// Once scaled down, once small enough to be used as is.
			for _, size := range [][2]int{{800, 400}, {80, 40}} {
				tb := GenerateThumbFromBytes(quadrantJPEG(t, size[0], size[1], exifTIFF(order, uint16(o))), GridSpec)
				if tb == nil {
					t.Fatalf("orientation %d: no thumbnail", o)
				}
				if portrait := tb.Height > tb.Width; portrait != (o >= 5) {
					t.Errorf("orientation %d: got %dx%d", o, tb.Width, tb.Height)
				}
				img, err := jpeg.Decode(bytes.NewReader(tb.Data))
				if err != nil {
					t.Fatal(err)
				}
				w, h := tb.Width, tb.Height
				got := string([]byte{
					quadrant(img.At(w/4, h/4)), quadrant(img.At(3*w/4, h/4)),
					quadrant(img.At(w/4, 3*h/4)), quadrant(img.At(3*w/4, 3*h/4)),
				})
				if got != want {
					t.Errorf("orientation %d (%v): corners %s, want %s", o, size, got, want)
				}
			}
		}
	}
}

func TestReadOrientationHostileInput(t *testing.T) {
	le := binary.LittleEndian
	good := exifTIFF(le, 6)
	if got := readOrientation(bytes.NewReader(good)); got != 6 {
		t.Errorf("bare TIFF: got %d, want 6", got)
	}
	farIFD := append([]byte{}, good...)
	le.PutUint32(farIFD[4:], 0xFFFFFFF0)
	manyEntries := append([]byte{}, good...)
	le.PutUint16(manyEntries[8:], 0xFFFF)
	for name, exif := range map[string][]byte{
		"none": nil, "empty": {}, "garbage": []byte("not a tiff header"),
		"truncated": good[:12], "out of range": exifTIFF(le, 9), "zero": exifTIFF(le, 0),
		"far IFD": farIFD,
	} {
		raw := quadrantJPEG(t, 80, 40, exif)
		if got := readOrientation(bytes.NewReader(raw)); got != 1 {
			t.Errorf("%s: got %d, want 1", name, got)
		}
		if GenerateThumbFromBytes(raw, GridSpec) == nil {
			t.Errorf("%s: a bad EXIF block must not cost the thumbnail", name)
		}
	}
	if got := readOrientation(bytes.NewReader(quadrantJPEG(t, 80, 40, manyEntries))); got != 6 {
		t.Errorf("overlong entry count: got %d, want 6", got)
	}
	for _, raw := range [][]byte{nil, {0xFF}, {0xFF, 0xD8, 0xFF, 0xE1, 0, 0}, {0xFF, 0xD8, 0xFF, 0xE1, 0xFF, 0xFF, 1}} {
		if got := readOrientation(bytes.NewReader(raw)); got != 1 {
			t.Errorf("%x: got %d, want 1", raw, got)
		}
	}
}

// Only image keys move on: a photo fix must not re-grab every video frame.
func TestVersionForCategory(t *testing.T) {
	if versionFor(categoryImage) != 2 {
		t.Errorf("image version = %d, want 2 (central IMAGE_REVISION)", versionFor(categoryImage))
	}
	for _, c := range []string{categoryVideo, categoryAudio, categoryModel3D} {
		if versionFor(c) != 1 {
			t.Errorf("%s version = %d, want 1", c, versionFor(c))
		}
	}
}
