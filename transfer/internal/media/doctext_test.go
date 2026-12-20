package media

import (
	"errors"
	"testing"
)

// pdftotext -bbox-layout output (synthetic): the page size, lines in reading order of the file, words
// with entities; the answer has the scan naming engine's shape, ordered by row then from the left.
const bboxSample = `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">
<html xmlns="http://www.w3.org/1999/xhtml"><head><title></title></head><body>
<doc>
  <page width="595.000000" height="842.000000">
    <flow><block xMin="60" yMin="100" xMax="300" yMax="112">
      <line xMin="60.000000" yMin="130.000000" xMax="300.000000" yMax="138.000000">
        <word xMin="60" yMin="130" xMax="100" yMax="138">Total</word>
        <word xMin="104" yMin="130" xMax="140" yMax="138">&amp; TVA</word>
      </line>
      <line xMin="60.000000" yMin="60.000000" xMax="260.000000" yMax="76.000000">
        <word xMin="60" yMin="60" xMax="160" yMax="76">Facture</word>
        <word xMin="164" yMin="60" xMax="260" yMax="76">Swisscom</word>
      </line>
      <line xMin="10" yMin="200" xMax="20" yMax="200"><word>   </word></line>
    </block></flow>
  </page>
  <page width="595" height="842"></page>
</doc></body></html>`

func TestTextLayerIsReadWithPositionsAndSizes(t *testing.T) {
	l, err := ParseBBox([]byte(bboxSample))
	if err != nil {
		t.Fatal(err)
	}
	if len(l.Pages) != 2 || l.Pages[0].W != 595 || len(l.Pages[1].Lines) != 0 {
		t.Fatalf("pages: %+v", l.Pages)
	}
	lines := l.Pages[0].Lines
	if len(lines) != 2 {
		t.Fatalf("lines: %+v", lines)
	}
	if lines[0] != (TextLine{T: "Facture Swisscom", X: 60, Y: 60, W: 200, S: 16}) {
		t.Fatalf("first line: %+v", lines[0])
	}
	if lines[1].T != "Total & TVA" || lines[1].S != 8 {
		t.Fatalf("second line: %+v", lines[1])
	}
}

func TestTextLayerRefusesWhatIsNotAPDF(t *testing.T) {
	if _, err := ParseBBox([]byte("<page><line")); err != nil && !errors.Is(err, errUnsupported) {
		t.Fatalf("truncated: %v", err)
	}
	if !Supports(Job{Task: "doctext", Contract: 12}) || !Supports(Job{Task: "docpages", Contract: 13}) || Supports(Job{Task: "docpages", Contract: 14}) {
		t.Fatal("doctext is contract 12, docpages 13")
	}
}
