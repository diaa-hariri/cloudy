package objects

import (
	"path/filepath"
	"testing"
)

func TestVariantFile(t *testing.T) {
	cases := map[string]string{
		"thumb":                 "thumb.webp",
		"motion":                "motion.mp4",
		"face:0123456789abcdef": filepath.Join("faces", "0123456789abcdef.webp"),
	}
	for variant, want := range cases {
		if file, _, ok := VariantFile(variant); !ok || file != want {
			t.Fatalf("%s: got %q %v", variant, file, ok)
		}
	}
	for _, bad := range []string{"face:../../x", "face:0123", "face:0123456789ABCDEF", "faces", "", "face:0123456789abcdef0"} {
		if _, _, ok := VariantFile(bad); ok {
			t.Fatalf("%q accepted", bad)
		}
	}
}
