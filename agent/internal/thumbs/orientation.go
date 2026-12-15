package thumbs

import (
	"bytes"
	"encoding/binary"
	"image"
	"image/color"
	"io"
)

// Go's image decoders ignore the EXIF orientation tag, so a portrait phone photo
// decodes lying on its side. These helpers read the tag (JPEG and TIFF) and view
// the decoded image upright. Central does the same through Pillow.

const orientationTag = 0x0112

// readOrientation returns the EXIF orientation (1-8), or 1 when the file has none
// or it cannot be read. It leaves r at an arbitrary offset.
func readOrientation(r io.ReadSeeker) int {
	var magic [4]byte
	if _, err := io.ReadFull(r, magic[:]); err != nil {
		return 1
	}
	if string(magic[:]) == "II*\x00" || string(magic[:]) == "MM\x00*" {
		return tiffOrientation(r)
	}
	if magic[0] != 0xFF || magic[1] != 0xD8 {
		return 1
	}
	if _, err := r.Seek(2, io.SeekStart); err != nil {
		return 1
	}
	// Walk the marker segments up to the image data. Bounded: a real header has a
	// few dozen segments at most.
	for range 256 {
		var h [4]byte
		if _, err := io.ReadFull(r, h[:]); err != nil || h[0] != 0xFF {
			return 1
		}
		size := int64(binary.BigEndian.Uint16(h[2:])) - 2
		if size < 0 || h[1] == 0xDA || h[1] == 0xD9 {
			return 1
		}
		if h[1] == 0xE1 {
			seg := make([]byte, size)
			if _, err := io.ReadFull(r, seg); err != nil {
				return 1
			}
			// APP1 also carries XMP; keep looking past it.
			if tiff, ok := bytes.CutPrefix(seg, []byte("Exif\x00\x00")); ok {
				return tiffOrientation(bytes.NewReader(tiff))
			}
			continue
		}
		if _, err := r.Seek(size, io.SeekCurrent); err != nil {
			return 1
		}
	}
	return 1
}

// tiffOrientation reads the tag from the first IFD of a TIFF structure.
func tiffOrientation(r io.ReadSeeker) int {
	var h [8]byte
	if _, err := r.Seek(0, io.SeekStart); err != nil {
		return 1
	}
	if _, err := io.ReadFull(r, h[:]); err != nil {
		return 1
	}
	var order binary.ByteOrder
	switch string(h[:4]) {
	case "II*\x00":
		order = binary.LittleEndian
	case "MM\x00*":
		order = binary.BigEndian
	default:
		return 1
	}
	if _, err := r.Seek(int64(order.Uint32(h[4:])), io.SeekStart); err != nil {
		return 1
	}
	var n [2]byte
	if _, err := io.ReadFull(r, n[:]); err != nil {
		return 1
	}
	entries := make([]byte, 12*int(order.Uint16(n[:])))
	read, _ := io.ReadFull(r, entries) // a truncated table may still hold the tag
	for e := entries[:read]; len(e) >= 12; e = e[12:] {
		if order.Uint16(e) != orientationTag {
			continue
		}
		if v := int(order.Uint16(e[8:])); order.Uint16(e[2:]) == 3 && v >= 1 && v <= 8 {
			return v
		}
		return 1
	}
	return 1
}

// orientedImage presents src turned upright without copying its pixels.
type orientedImage struct {
	src         image.Image
	orientation int
	w, h        int // upright size
}

func oriented(img image.Image, orientation int) image.Image {
	if orientation < 2 || orientation > 8 {
		return img
	}
	w, h := img.Bounds().Dx(), img.Bounds().Dy()
	if orientation >= 5 {
		w, h = h, w
	}
	return &orientedImage{src: img, orientation: orientation, w: w, h: h}
}

func (o *orientedImage) ColorModel() color.Model { return o.src.ColorModel() }
func (o *orientedImage) Bounds() image.Rectangle { return image.Rect(0, 0, o.w, o.h) }

func (o *orientedImage) At(x, y int) color.Color {
	mx, my := o.w-1-x, o.h-1-y
	switch o.orientation {
	case 2: // mirrored
		x = mx
	case 3: // upside down
		x, y = mx, my
	case 4: // flipped
		y = my
	case 5: // transposed
		x, y = y, x
	case 6: // needs a quarter turn clockwise
		x, y = y, mx
	case 7: // transversed
		x, y = my, mx
	case 8: // needs a quarter turn counter-clockwise
		x, y = my, x
	}
	b := o.src.Bounds()
	return o.src.At(b.Min.X+x, b.Min.Y+y)
}
