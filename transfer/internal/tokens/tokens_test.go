package tokens

import (
	"crypto/ed25519"
	"crypto/rand"
	"errors"
	"strings"
	"testing"
	"time"
)

const id = "0193a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"

func TestTicketRoundTripAndRefusals(t *testing.T) {
	pub, priv, _ := ed25519.GenerateKey(rand.Reader)
	otherPub, otherPriv, _ := ed25519.GenerateKey(rand.Reader)
	_ = otherPub
	now := time.Now()
	good := Sign(priv, Ticket{Typ: "upload", ID: id, User: "u", Size: 5, Expires: now.Add(time.Minute).Unix()})
	var tk Ticket
	if err := Verify(pub, good, "upload", now, &tk); err != nil || tk.Size != 5 || tk.ID != id {
		t.Fatalf("valid ticket refused: %v %+v", err, tk)
	}
	tampered := good[:len(good)-3] + "AAA"
	cases := map[string]string{
		"other key":   Sign(otherPriv, Ticket{Typ: "upload", ID: id, Expires: now.Add(time.Minute).Unix()}),
		"wrong type":  Sign(priv, Ticket{Typ: "download", ID: id, Expires: now.Add(time.Minute).Unix()}),
		"bad id":      Sign(priv, Ticket{Typ: "upload", ID: "../x", Expires: now.Add(time.Minute).Unix()}),
		"tampered":    tampered,
		"garbage":     "c1.x.y",
		"no prefix":   strings.TrimPrefix(good, "c1."),
		"too long":    "c1." + strings.Repeat("a", MaxTokenLength),
		"payload sub": "c1." + strings.Split(Sign(priv, Ticket{Typ: "upload", ID: id, Size: 999, Expires: now.Add(time.Minute).Unix()}), ".")[1] + "." + strings.Split(good, ".")[2],
	}
	for name, tok := range cases {
		if err := Verify(pub, tok, "upload", now, &tk); !errors.Is(err, ErrInvalid) {
			t.Errorf("%s: got %v", name, err)
		}
	}
	expired := Sign(priv, Ticket{Typ: "upload", ID: id, Expires: now.Unix()})
	if err := Verify(pub, expired, "upload", now, &tk); !errors.Is(err, ErrExpired) {
		t.Errorf("expired: got %v", err)
	}
}

func TestSessionTokens(t *testing.T) {
	secret := []byte("0123456789abcdef0123456789abcdef")
	tok := SessionToken(secret, id)
	if !VerifySession(secret, id, tok) {
		t.Fatal("valid session token refused")
	}
	other := "0193a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5c"
	if VerifySession(secret, other, tok) || VerifySession([]byte("another-secret-another-secret-xx"), id, tok) || VerifySession(secret, id, "") {
		t.Fatal("session token accepted for the wrong upload or secret")
	}
}
