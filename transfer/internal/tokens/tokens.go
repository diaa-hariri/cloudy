// Package tokens verifies the Ed25519-signed tickets and download tokens that Cloudy Core issues,
// and issues the HMAC session tokens that bind a client to one upload.
//
// Signed token format: "c1." + base64url(JSON claims) + "." + base64url(Ed25519 signature over the
// first two parts). The transfer service holds only the public key, so it cannot mint tickets.
package tokens

import (
	"crypto/ed25519"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"errors"
	"regexp"
	"strings"
	"time"
)

const MaxTokenLength = 4096

var (
	ErrInvalid = errors.New("invalid_token")
	ErrExpired = errors.New("token_expired")
	b64        = base64.RawURLEncoding
	uuidRE     = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`)
)

func ValidID(id string) bool { return uuidRE.MatchString(id) }

// Ticket authorises creating exactly one upload session (its jti is the upload id).
type Ticket struct {
	Typ         string `json:"typ"`
	ID          string `json:"jti"`
	User        string `json:"sub"`
	Device      string `json:"dev"`
	Epoch       int64  `json:"ep"`
	App         string `json:"app"`
	Size        int64  `json:"size"`
	SHA256      string `json:"sha256,omitempty"`
	Reservation string `json:"res"`
	Expires     int64  `json:"exp"`
}

// Download authorises repeated (Range) reads of one committed object until it expires.
type Download struct {
	Typ         string `json:"typ"`
	ID          string `json:"jti"`
	Ref         string `json:"ref"`
	Key         string `json:"key"`
	Path        string `json:"pth,omitempty"` // recorded name at issue time (empty: legacy layout)
	User        string `json:"sub"`
	Device      string `json:"dev"`
	Epoch       int64  `json:"ep"`
	Session     string `json:"ss"`
	Link        string `json:"ln,omitempty"` // share link the request comes through (no account)
	Size        int64  `json:"size"`
	Name        string `json:"name"`
	ContentType string `json:"ct"`
	Inline      bool   `json:"inline"`
	Expires     int64  `json:"exp"`
}

// Derived authorises reads of one derived image (thumbnail or preview) of a committed object. Core
// issues identical tokens for a whole time bucket, so browsers can cache the images.
type Derived struct {
	Typ     string `json:"typ"`
	ID      string `json:"jti"`
	Ref     string `json:"ref"`
	Key     string `json:"key"`
	Variant string `json:"var"`
	User    string `json:"sub"`
	Device  string `json:"dev"`
	Epoch   int64  `json:"ep"`
	Session string `json:"ss"`
	Link    string `json:"ln,omitempty"` // share link the request comes through (no account)
	Expires int64  `json:"exp"`
}

// Archive authorises one ZIP download of several committed objects. The list of files stays in Core
// (keyed by the token id) and is fetched, re-checked, when the download starts.
type Archive struct {
	Typ     string `json:"typ"`
	ID      string `json:"jti"`
	User    string `json:"sub"`
	Device  string `json:"dev"`
	Epoch   int64  `json:"ep"`
	Session string `json:"ss"`
	Link    string `json:"ln,omitempty"`
	Name    string `json:"name"`
	Expires int64  `json:"exp"`
}

func Verify(pub ed25519.PublicKey, token, typ string, now time.Time, out any) error {
	if len(token) > MaxTokenLength || !strings.HasPrefix(token, "c1.") {
		return ErrInvalid
	}
	parts := strings.Split(token, ".")
	if len(parts) != 3 {
		return ErrInvalid
	}
	sig, err := b64.DecodeString(parts[2])
	if err != nil || !ed25519.Verify(pub, []byte(parts[0]+"."+parts[1]), sig) {
		return ErrInvalid
	}
	payload, err := b64.DecodeString(parts[1])
	if err != nil {
		return ErrInvalid
	}
	var head struct {
		Typ     string `json:"typ"`
		ID      string `json:"jti"`
		Expires int64  `json:"exp"`
	}
	if json.Unmarshal(payload, &head) != nil || head.Typ != typ || !ValidID(head.ID) {
		return ErrInvalid
	}
	if now.Unix() >= head.Expires {
		return ErrExpired
	}
	if json.Unmarshal(payload, out) != nil {
		return ErrInvalid
	}
	return nil
}

// Sign is used only by tests (Cloudy Core signs real tokens).
func Sign(priv ed25519.PrivateKey, claims any) string {
	payload, _ := json.Marshal(claims)
	signed := "c1." + b64.EncodeToString(payload)
	return signed + "." + b64.EncodeToString(ed25519.Sign(priv, []byte(signed)))
}

// SessionToken binds a client to one upload; the upload's owner, device and limits are kept
// server-side, so the token needs to carry only the upload id.
func SessionToken(secret []byte, uploadID string) string {
	return "us1." + uploadID + "." + b64.EncodeToString(sessionMAC(secret, uploadID))
}

func VerifySession(secret []byte, uploadID, token string) bool {
	want := SessionToken(secret, uploadID)
	return len(token) == len(want) && hmac.Equal([]byte(token), []byte(want))
}

func sessionMAC(secret []byte, uploadID string) []byte {
	m := hmac.New(sha256.New, secret)
	m.Write([]byte("cloudy-upload-session:" + uploadID))
	return m.Sum(nil)
}
