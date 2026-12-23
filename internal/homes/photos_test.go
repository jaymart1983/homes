package homes

import (
	"encoding/hex"
	"encoding/json"
	"net/url"
	"os"
	"path/filepath"
	"testing"
)

type signingContract struct {
	ProxyOrigin string `json:"proxy_origin"`
	TestHMACHex string `json:"test_hmac_hex"`
	Vectors     []struct {
		Purpose   string `json:"purpose"`
		Size      string `json:"size"`
		Path      string `json:"path"`
		Expiry    int64  `json:"expiry"`
		Signature string `json:"signature"`
	} `json:"vectors"`
	AlertVectors []struct {
		Timestamp int64  `json:"timestamp"`
		Body      string `json:"body"`
		Signature string `json:"signature"`
	} `json:"alert_vectors"`
	ValidPaths   []string `json:"valid_paths"`
	InvalidPaths []string `json:"invalid_paths"`
	GroupKeys    []struct {
		Path  string `json:"path"`
		Group string `json:"group"`
	} `json:"group_keys"`
	Mail struct {
		Vector struct {
			Purpose   string `json:"purpose"`
			Size      string `json:"size"`
			Target    string `json:"target"`
			Path      string `json:"path"`
			Expiry    int64  `json:"expiry"`
			Signature string `json:"signature"`
		} `json:"vector"`
		ValidTargets   []string `json:"valid_targets"`
		InvalidTargets []string `json:"invalid_targets"`
	} `json:"mail"`
}

func TestPhotoSigningContractVectors(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "contracts", "img-proxy-signing.json"))
	if err != nil {
		t.Fatalf("read contract: %v", err)
	}
	var c signingContract
	if err := json.Unmarshal(raw, &c); err != nil {
		t.Fatalf("parse contract: %v", err)
	}
	key, err := hex.DecodeString(c.TestHMACHex)
	if err != nil {
		t.Fatalf("decode key: %v", err)
	}
	signer, err := NewPhotoSigner(c.ProxyOrigin, key)
	if err != nil {
		t.Fatalf("NewPhotoSigner: %v", err)
	}

	for _, v := range c.Vectors {
		got, err := signer.Sign(v.Purpose, v.Size, v.Path, v.Expiry)
		if err != nil {
			t.Fatalf("Sign(%s,%s,%s): %v", v.Purpose, v.Size, v.Path, err)
		}
		if got != v.Signature {
			t.Errorf("Sign(%s,%s,%s) = %q, want %q", v.Purpose, v.Size, v.Path, got, v.Signature)
		}
	}

	for _, av := range c.AlertVectors {
		got := signer.SignAlert(av.Timestamp, []byte(av.Body))
		if got != av.Signature {
			t.Errorf("SignAlert(%d) = %q, want %q", av.Timestamp, got, av.Signature)
		}
		if !signer.VerifyAlert(av.Timestamp, []byte(av.Body), av.Signature) {
			t.Errorf("VerifyAlert(%d) failed for valid signature", av.Timestamp)
		}
		if signer.VerifyAlert(av.Timestamp, []byte(av.Body), "wrong") {
			t.Errorf("VerifyAlert(%d) accepted wrong signature", av.Timestamp)
		}
	}

	for _, p := range c.ValidPaths {
		if !ValidatePhotoPath(p) {
			t.Errorf("ValidatePhotoPath(%q) = false, want true", p)
		}
	}
	for _, p := range c.InvalidPaths {
		if ValidatePhotoPath(p) {
			t.Errorf("ValidatePhotoPath(%q) = true, want false", p)
		}
	}

	for _, gk := range c.GroupKeys {
		if got := GroupKey(gk.Path); got != gk.Group {
			t.Errorf("GroupKey(%q) = %q, want %q", gk.Path, got, gk.Group)
		}
	}

	mv := c.Mail.Vector
	gotMail, err := signer.Sign(mv.Purpose, mv.Size, mv.Path, mv.Expiry)
	if err != nil || gotMail != mv.Signature {
		t.Errorf("mail vector = %q (err=%v), want %q", gotMail, err, mv.Signature)
	}

	proxyU, _ := url.Parse(c.ProxyOrigin)
	for _, target := range c.Mail.ValidTargets {
		if !ValidateMailImageTarget(target, "app.scoutguide.net", proxyU.Hostname()) {
			t.Errorf("ValidateMailImageTarget(%q) = false, want true", target)
		}
	}
	for _, target := range c.Mail.InvalidTargets {
		if ValidateMailImageTarget(target, "app.scoutguide.net", proxyU.Hostname()) {
			t.Errorf("ValidateMailImageTarget(%q) = true, want false", target)
		}
	}
}
