package media

import (
	"bytes"
	"context"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"
)

// The text layer of a PDF for an app (task "doctext", contract 12, D-182): poppler's pdftotext reads at most
// textPages pages with each word's box, in the office worker's sandbox. The answer has the shape the scan
// naming engine reads (the Cloudy Scan Bridge's layout.json): lines with their left edge, top (from the top of
// the page), width and size. Nothing is written to storage and no text is logged.

const (
	textPages    = 8
	textLines    = 400 // per page
	textLineRune = 300
	textOutput   = 8 << 20 // pdftotext's XHTML for 8 pages stays far below this
)

type TextLine struct {
	T string  `json:"t"`
	X float64 `json:"x"`
	Y float64 `json:"y"`
	W float64 `json:"w"`
	S float64 `json:"s"`
}

type TextPage struct {
	W     float64    `json:"w"`
	H     float64    `json:"h"`
	Lines []TextLine `json:"lines"`
}

type TextLayout struct {
	Pages []TextPage `json:"pages"`
}

// DocText returns the text layer of a stored PDF (an empty layout when it has none).
func (w *Worker) DocText(ctx context.Context, job Job) (*TextLayout, error) {
	src, err := w.Objects.Resolve(job.Key, job.Path)
	if err != nil {
		return nil, err
	}
	f, err := os.Open(src)
	if err != nil {
		return nil, fmt.Errorf("object missing: %w", err)
	}
	head := make([]byte, 5)
	n, _ := io.ReadFull(f, head)
	info, statErr := f.Stat()
	f.Close()
	if string(head[:n]) != "%PDF-" || statErr != nil || info.Size() > maxDocumentBytes {
		return nil, errUnsupported
	}
	ctx, cancel := context.WithTimeout(ctx, time.Minute)
	defer cancel()
	work := filepath.Join(w.Root, "derived", ".work", job.ID+"-text")
	_ = os.RemoveAll(work)
	if err := os.MkdirAll(work, 0o700); err != nil {
		return nil, err
	}
	defer os.RemoveAll(work)
	out := filepath.Join(work, "layout.html")
	if _, err := w.Run(ctx, "pdftotext", "-q", "-bbox-layout", "-f", "1", "-l", strconv.Itoa(textPages),
		"-enc", "UTF-8", src, out); err != nil {
		return nil, errUnsupported // damaged or encrypted: the app keeps its fallback
	}
	data, err := os.ReadFile(out)
	if err != nil {
		return nil, err
	}
	if len(data) > textOutput {
		return nil, errors.New("text layer too large")
	}
	return ParseBBox(data)
}

// ParseBBox reads pdftotext -bbox-layout XHTML: <page width height><flow><block><line xMin yMin xMax yMax>
// <word …>text</word>…. A line's size is its box height (the invisible OCR text is scaled to each word's
// printed height, so it follows how large the text is printed; only ratios between lines are used).
func ParseBBox(data []byte) (*TextLayout, error) {
	d := xml.NewDecoder(bytes.NewReader(data))
	d.Strict = false
	d.AutoClose = xml.HTMLAutoClose
	d.Entity = xml.HTMLEntity
	layout := &TextLayout{Pages: []TextPage{}}
	var page *TextPage
	var line *TextLine
	var words []string
	var inWord bool
	var box [4]float64
	attr := func(e xml.StartElement, name string) float64 {
		for _, a := range e.Attr {
			if a.Name.Local == name {
				v, _ := strconv.ParseFloat(a.Value, 64)
				if math.IsNaN(v) || math.IsInf(v, 0) {
					return 0
				}
				return v
			}
		}
		return 0
	}
	for {
		tok, err := d.Token()
		if err == io.EOF {
			break
		}
		if err != nil {
			return nil, errUnsupported
		}
		switch t := tok.(type) {
		case xml.StartElement:
			switch t.Name.Local {
			case "page":
				if len(layout.Pages) >= textPages {
					return finish(layout), nil
				}
				layout.Pages = append(layout.Pages, TextPage{W: round1(attr(t, "width")), H: round1(attr(t, "height")), Lines: []TextLine{}})
				page = &layout.Pages[len(layout.Pages)-1]
			case "line":
				line = &TextLine{}
				words = words[:0]
				box = [4]float64{attr(t, "xMin"), attr(t, "yMin"), attr(t, "xMax"), attr(t, "yMax")}
			case "word":
				inWord = line != nil
				words = append(words, "")
			}
		case xml.CharData:
			if inWord && len(words) > 0 {
				words[len(words)-1] += string(t)
			}
		case xml.EndElement:
			switch t.Name.Local {
			case "word":
				inWord = false
			case "line":
				if line != nil && page != nil && len(page.Lines) < textLines {
					text := strings.Join(strings.Fields(strings.Join(words, " ")), " ")
					if r := []rune(text); len(r) > textLineRune {
						text = string(r[:textLineRune])
					}
					if text != "" && box[3] > box[1] {
						page.Lines = append(page.Lines, TextLine{T: text, X: round1(box[0]), Y: round1(box[1]),
							W: round1(box[2] - box[0]), S: round1(box[3] - box[1])})
					}
				}
				line = nil
			case "page":
				page = nil
			}
		}
	}
	return finish(layout), nil
}

// finish orders each page's lines as the engine expects: by row (4 pt bands), then from the left.
func finish(l *TextLayout) *TextLayout {
	for i := range l.Pages {
		lines := l.Pages[i].Lines
		sort.SliceStable(lines, func(a, b int) bool {
			ra, rb := math.Round(lines[a].Y/4), math.Round(lines[b].Y/4)
			if ra != rb {
				return ra < rb
			}
			return lines[a].X < lines[b].X
		})
	}
	return l
}

func round1(v float64) float64 { return math.Round(v*10) / 10 }
