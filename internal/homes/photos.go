// Package homes implements the Homes real-estate domain, photo-proxy signing (E-7),
// output scrubbing (E-8), per-user isolation & sharing, PostGIS queries, mortgage math,
// MCP tools, and background jobs on top of homelab-ops/platform.
package homes

import (
	"crypto/hmac"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"errors"
	"fmt"
	"net"
	"net/url"
	"path"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/jaymart1983/homes/internal/egress"
)

const (
	DefaultImgProxyOrigin = "https://img.example.com"
	TimestampHeader       = "X-Scout-Timestamp"
	SignatureHeader       = "X-Scout-Signature"
)

var (
	validPhotoPathRe = regexp.MustCompile(`^/photo/[A-Za-z0-9._/-]+$`)
	groupKeyRe       = regexp.MustCompile(`^/photo/([^/]+)/(?:islphoto|bigphoto)/[^/]+/(?:genIslnoResize\.)?([A-Za-z0-9]+)_[0-9]+_[0-9]+\.[A-Za-z0-9]+$`)
	validPurposes    = map[string]bool{"view": true, "keep": true, "agent": true, "admin": true, "mail": true}
	validSizes       = map[string]bool{"m": true, "l": true, "-": true}
)

// PhotoSigner signs and verifies photo-proxy URLs and alert webhooks per scout/contracts/img-proxy-signing.json.
type PhotoSigner struct {
	origin string
	key    []byte
}

// ValidateProxyOrigin validates that rawOrigin is https://<host> with no port, no path, and not a portal host.
func ValidateProxyOrigin(rawOrigin string) (string, error) {
	s := strings.TrimRight(strings.TrimSpace(rawOrigin), "/")
	if s == "" {
		return "", errors.New("photo proxy origin is empty")
	}
	u, err := url.Parse(s)
	if err != nil || u.Scheme != "https" || u.Host == "" || u.User != nil {
		return "", fmt.Errorf("invalid photo proxy origin %q: must be https://<host>", rawOrigin)
	}
	if u.Port() != "" || (u.Path != "" && u.Path != "/") || u.RawQuery != "" || u.Fragment != "" {
		return "", fmt.Errorf("invalid photo proxy origin %q: no port, path, query, or fragment allowed", rawOrigin)
	}
	host := strings.ToLower(u.Hostname())
	if egress.IsPortalHost(host) {
		return "", fmt.Errorf("photo proxy origin %q cannot be a portal host", rawOrigin)
	}
	return "https://" + host, nil
}

// NewPhotoSigner constructs a PhotoSigner from a validated origin and raw or base64-encoded 32-byte key.
func NewPhotoSigner(origin string, keyBytes []byte) (*PhotoSigner, error) {
	clean, err := ValidateProxyOrigin(origin)
	if err != nil {
		return nil, err
	}
	if len(keyBytes) < 16 {
		return nil, errors.New("photo proxy signing key must be at least 16 bytes")
	}
	cp := make([]byte, len(keyBytes))
	copy(cp, keyBytes)
	return &PhotoSigner{origin: clean, key: cp}, nil
}

// DecodeSigningKey decodes a base64 (std or raw/url) signing key from IMG_PROXY_KEY.
func DecodeSigningKey(raw string) ([]byte, error) {
	s := strings.TrimSpace(raw)
	if s == "" {
		return nil, nil
	}
	for _, enc := range []*base64.Encoding{base64.StdEncoding, base64.RawStdEncoding, base64.URLEncoding, base64.RawURLEncoding} {
		if b, err := enc.DecodeString(s); err == nil && len(b) >= 16 {
			return b, nil
		}
	}
	return nil, errors.New("IMG_PROXY_KEY must be valid base64 of at least 16 bytes")
}

// Origin returns the validated photo-proxy origin (https://<host>).
func (s *PhotoSigner) Origin() string {
	if s == nil {
		return ""
	}
	return s.origin
}

// ValidatePhotoPath checks whether p is a canonical, traversal-free Redfin photo path (/photo/...).
func ValidatePhotoPath(p string) bool {
	if !strings.HasPrefix(p, "/photo/") || len(p) <= len("/photo/") {
		return false
	}
	if strings.HasSuffix(p, "/") || strings.Contains(p, "//") || strings.Contains(p, "\\") {
		return false
	}
	if strings.ContainsAny(p, " ?#\r\n\t%") {
		return false
	}
	if !validPhotoPathRe.MatchString(p) {
		return false
	}
	for _, seg := range strings.Split(p[1:], "/") {
		if seg == "" || seg == "." || seg == ".." {
			return false
		}
	}
	return path.Clean(p) == p
}

// GroupKey extracts "<mls>:<listing>" from a canonical Redfin photo path.
func GroupKey(p string) string {
	m := groupKeyRe.FindStringSubmatch(p)
	if len(m) != 3 {
		return ""
	}
	return m[1] + ":" + m[2]
}

// Sign computes the 16-byte truncated HMAC-SHA256 base64url signature per img-proxy-signing.json.
func (s *PhotoSigner) Sign(purpose, size, photoPath string, expiry int64) (string, error) {
	if !validPurposes[purpose] {
		return "", fmt.Errorf("invalid purpose %q", purpose)
	}
	if !validSizes[size] {
		return "", fmt.Errorf("invalid size %q", size)
	}
	msg := fmt.Sprintf("scout-img-proxy/v1\n%s\n%s\n%s\n%d", purpose, size, photoPath, expiry)
	mac := hmac.New(sha256.New, s.key)
	mac.Write([]byte(msg))
	sum := mac.Sum(nil)
	return base64.RawURLEncoding.EncodeToString(sum[:16]), nil
}

// SignPhotoURL returns a full signed proxy URL (<origin>/r/<size><path>?e=<expiry>&s=<sig>[&a=1]).
func (s *PhotoSigner) SignPhotoURL(purpose, size, photoPath string, expiry int64) (string, error) {
	if s == nil {
		return "", errors.New("photo proxy signer is disabled")
	}
	if size != "m" && size != "l" {
		return "", fmt.Errorf("invalid photo size %q", size)
	}
	if !ValidatePhotoPath(photoPath) {
		return "", fmt.Errorf("invalid photo path %q", photoPath)
	}
	sig, err := s.Sign(purpose, size, photoPath, expiry)
	if err != nil {
		return "", err
	}
	out := fmt.Sprintf("%s/r/%s%s?e=%d&s=%s", s.origin, size, photoPath, expiry, sig)
	if purpose == "agent" {
		out += "&a=1"
	}
	return out, nil
}

// SignViewURL signs a browser viewing photo URL valid for ttl.
func (s *PhotoSigner) SignViewURL(size, photoPath string, ttl time.Duration) (string, error) {
	if ttl <= 0 {
		ttl = 6 * time.Hour
	}
	return s.SignPhotoURL("view", size, photoPath, time.Now().UTC().Add(ttl).Unix())
}

// SignAlert computes the full 32-byte HMAC-SHA256 base64url alert webhook signature.
func (s *PhotoSigner) SignAlert(timestamp int64, body []byte) string {
	mac := hmac.New(sha256.New, s.key)
	mac.Write([]byte("scout-img-alert/v1\n"))
	mac.Write([]byte(strconv.FormatInt(timestamp, 10)))
	mac.Write([]byte("\n"))
	mac.Write(body)
	return base64.RawURLEncoding.EncodeToString(mac.Sum(nil))
}

// VerifyAlert verifies X-Scout-Timestamp and X-Scout-Signature in constant time.
func (s *PhotoSigner) VerifyAlert(timestamp int64, body []byte, sig string) bool {
	if s == nil || sig == "" {
		return false
	}
	want := s.SignAlert(timestamp, body)
	return subtle.ConstantTimeCompare([]byte(want), []byte(sig)) == 1
}

// ValidateMailImageTarget validates a remote image target URL for the /m/ mail image proxy route.
func ValidateMailImageTarget(rawURL string, appHost, proxyHost string) bool {
	s := strings.TrimSpace(rawURL)
	if s == "" || strings.ContainsAny(s, " \r\n\t\\") {
		return false
	}
	u, err := url.Parse(s)
	if err != nil || (u.Scheme != "https" && u.Scheme != "http") || u.Host == "" || u.User != nil {
		return false
	}
	if u.Port() != "" {
		return false
	}
	host := strings.ToLower(strings.TrimSuffix(u.Hostname(), "."))
	if host == "" || !strings.Contains(host, ".") || strings.HasSuffix(host, ".local") || strings.HasSuffix(host, ".internal") {
		return false
	}
	if ip := net.ParseIP(host); ip != nil {
		return false
	}
	// Reject decimal integer IPv4 encodings like http://2130706433/
	if _, err := strconv.ParseUint(host, 10, 64); err == nil {
		return false
	}
	if egress.IsPortalHost(host) {
		return false
	}
	if appHost != "" && strings.EqualFold(host, appHost) {
		return false
	}
	if proxyHost != "" && strings.EqualFold(host, proxyHost) {
		return false
	}
	return true
}

// SignMailImageURL signs a /m/<base64url(target)> image proxy URL.
func (s *PhotoSigner) SignMailImageURL(targetURL string, expiry int64, appHost string) (string, error) {
	proxyHost := ""
	if u, err := url.Parse(s.origin); err == nil {
		proxyHost = u.Hostname()
	}
	if !ValidateMailImageTarget(targetURL, appHost, proxyHost) {
		return "", errors.New("invalid mail image target URL")
	}
	p := "/m/" + base64.RawURLEncoding.EncodeToString([]byte(targetURL))
	sig, err := s.Sign("mail", "-", p, expiry)
	if err != nil {
		return "", err
	}
	return fmt.Sprintf("%s%s?e=%d&s=%s", s.origin, p, expiry, sig), nil
}
