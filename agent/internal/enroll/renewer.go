package enroll

import (
	"context"
	"crypto"
	"crypto/ecdsa"
	"crypto/ed25519"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/rsa"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"encoding/hex"
	"fmt"
	"io"
	"log/slog"
	mrand "math/rand/v2"
	"net"
	"net/http"
	"strings"
	"sync"
	"time"

	"github.com/smallstep/certificates/api"
	"github.com/smallstep/certificates/ca"
	"go.step.sm/crypto/jose"
)

// RenewClient is the subset of *ca.Client the renewal daemon needs.
// RenewWithContext performs the mTLS /renew (authenticated by the CURRENT cert
// carried on the supplied transport — no new OTT, spike verdict 4); Roots
// refreshes trust anchors after a CA rotation.
//
// RenewWithTokenAndContext is the renew-after-expiry path: a TLS server refuses
// an expired client cert, so an expired leaf cannot use the mTLS renew at all
// (live: an agent went dark for weeks after its 48 h leaf lapsed). Instead the
// agent proves possession with an x5cInsecure JWT signed by the CURRENT key,
// which step-ca accepts when the provisioner sets allowRenewalAfterExpiry.
type RenewClient interface {
	RenewWithContext(ctx context.Context, tr http.RoundTripper) (*api.SignResponse, error)
	RenewWithTokenAndContext(ctx context.Context, token string) (*api.SignResponse, error)
	Roots() (*api.RootsResponse, error)
}

// Renewer runs the background certificate-renewal loop: it renews at ~2/3 of
// the cert lifetime (plus jitter), retries transient failures with capped
// exponential backoff, and honours the CA's allowRenewalAfterExpiry grace by
// still attempting a renew when the current cert is already (slightly) expired.
type Renewer struct {
	Store *CertStore
	CAURL string
	// RootSHA256 pins the CA root for the default client factory. The renew
	// transport itself trusts the persisted roots.pem (refreshed on rotation).
	RootSHA256 string

	Logger *slog.Logger

	// OnRenew, if set, is invoked with the freshly issued leaf after every
	// successful renewal. Used by tests/observability; must not block.
	OnRenew func(*x509.Certificate)

	// Tunables (zero values fall back to the constants below).
	RenewFraction  float64       // fraction of lifetime elapsed before renewing (default 2/3)
	JitterFraction float64       // +/- jitter applied to the scheduled delay (default 0.10)
	BackoffMin     time.Duration // initial retry backoff (default 30s)
	BackoffMax     time.Duration // backoff cap (default 15m)

	// statusMu guards the renewal outcome that Status reports.
	statusMu     sync.Mutex
	failingSince time.Time
	lastErr      string

	// Injectable seams for tests.
	now           func() time.Time
	clientFactory func(caURL, rootSHA256 string) (RenewClient, error)
}

const (
	defaultRenewFraction  = 2.0 / 3.0
	defaultJitterFraction = 0.10
	defaultBackoffMin     = 30 * time.Second
	defaultBackoffMax     = 15 * time.Minute
	// renewAttemptTimeout bounds one renewal round-trip so a black-holed
	// connection to step-ca cannot stall the renewer until the cert expires.
	renewAttemptTimeout = 60 * time.Second
	// renewTokenTTL is the validity of a renew-after-expiry token. step-ca
	// allows one minute of clock leeway on top.
	renewTokenTTL = 5 * time.Minute
)

// RenewStatus is the state of the certificate and of its renewal.
type RenewStatus struct {
	NotAfter     time.Time // zero when the certificate cannot be read
	FailingSince time.Time // zero while renewal works
	LastError    string
}

// Status reports when the certificate on disk expires and whether renewing it is
// failing, so central can warn while the agent can still reach it.
func (r *Renewer) Status() RenewStatus {
	r.statusMu.Lock()
	st := RenewStatus{FailingSince: r.failingSince, LastError: r.lastErr}
	r.statusMu.Unlock()
	if leaf, err := r.currentLeaf(); err == nil {
		st.NotAfter = leaf.NotAfter
	}
	return st
}

func (r *Renewer) recordOutcome(err error) {
	r.statusMu.Lock()
	defer r.statusMu.Unlock()
	if err == nil {
		r.failingSince, r.lastErr = time.Time{}, ""
		return
	}
	if r.failingSince.IsZero() {
		r.failingSince = r.clock()
	}
	r.lastErr = err.Error()
}

func (r *Renewer) logger() *slog.Logger {
	if r.Logger != nil {
		return r.Logger
	}
	return slog.New(slog.NewTextHandler(io.Discard, nil))
}

func (r *Renewer) clock() time.Time {
	if r.now != nil {
		return r.now()
	}
	return time.Now()
}

func (r *Renewer) renewFraction() float64 {
	if r.RenewFraction > 0 && r.RenewFraction < 1 {
		return r.RenewFraction
	}
	return defaultRenewFraction
}

func (r *Renewer) jitterFraction() float64 {
	if r.JitterFraction > 0 {
		return r.JitterFraction
	}
	return defaultJitterFraction
}

func (r *Renewer) backoffMin() time.Duration {
	if r.BackoffMin > 0 {
		return r.BackoffMin
	}
	return defaultBackoffMin
}

func (r *Renewer) backoffMax() time.Duration {
	if r.BackoffMax > 0 {
		return r.BackoffMax
	}
	return defaultBackoffMax
}

// Run drives the renewal loop until ctx is cancelled, at which point it returns
// ctx.Err() for a clean shutdown. It never returns while ctx is live: a renewal
// failure, or an unreadable cert file, is retried with backoff.
func (r *Renewer) Run(ctx context.Context) error {
	log := r.logger()
	backoff := r.backoffMin()
	failing := false
	renewed := false

	for {
		leaf, err := r.currentLeaf()
		if err != nil {
			// Retried, never fatal: a transient read failure (an AV scanner or
			// a reissue holding agent.crt open on Windows) used to end the
			// renewer for good while the rest of the daemon ran on, so the
			// cert then expired silently. A reissue fixes a truly missing cert
			// and this loop picks it up.
			r.recordOutcome(err)
			log.Warn("renewer: cannot read current cert; retrying", "backoff", backoff.String(), "err", err)
			if !sleepCtx(ctx, backoff) {
				return ctx.Err()
			}
			backoff = nextBackoff(backoff, r.backoffMax())
			continue
		}

		var wait time.Duration
		if failing {
			wait = backoff
		} else {
			// Nothing but an unreadable file can have been recorded here.
			r.recordOutcome(nil)
			wait = r.renewDelay(leaf)
			if renewed {
				// A clock far ahead makes even a new certificate look due.
				wait = max(wait, r.backoffMin())
			}
		}
		log.Debug("scheduling renewal", "wait", wait.String(), "not_after", leaf.NotAfter)

		if !r.sleepUntilDue(ctx, wait) {
			return ctx.Err()
		}

		if err := r.renewOnce(ctx); err != nil {
			failing = true
			r.recordOutcome(err)
			log.Warn("renewal attempt failed; backing off", "backoff", backoff.String(), "err", err)
			backoff = nextBackoff(backoff, r.backoffMax())
			continue
		}
		failing = false
		renewed = true
		r.recordOutcome(nil)
		backoff = r.backoffMin()
		log.Info("certificate renewed")
	}
}

// wakeEvery is how often a long wait looks at the clock again.
const wakeEvery = 15 * time.Minute

// sleepUntilDue waits for d by the calendar clock. A timer stands still while the
// machine sleeps, so after a long suspend one timer for the whole wait could go
// off after the certificate had expired. False when ctx ended first.
func (r *Renewer) sleepUntilDue(ctx context.Context, d time.Duration) bool {
	due := r.clock().Round(0).Add(d) // Round(0) drops the monotonic reading
	for {
		step := min(d, wakeEvery)
		if !sleepCtx(ctx, step) {
			return false
		}
		if d -= step; d <= 0 || !r.clock().Round(0).Before(due) {
			return true
		}
	}
}

// renewDelay computes how long to wait before renewing the given leaf: from now
// until the point ~renewFraction of the cert's lifetime has elapsed, plus
// bounded jitter. A cert already past that point (or expired) yields ~0 so the
// renew is attempted immediately (allowRenewalAfterExpiry grace path).
func (r *Renewer) renewDelay(leaf *x509.Certificate) time.Duration {
	lifetime := leaf.NotAfter.Sub(leaf.NotBefore)
	if lifetime <= 0 {
		return 0
	}
	target := leaf.NotBefore.Add(time.Duration(float64(lifetime) * r.renewFraction()))
	d := target.Sub(r.clock())
	if d < 0 {
		d = 0
	}
	return applyJitter(d, r.jitterFraction())
}

// renewOnce performs a single mTLS renewal: it presents the current cert on the
// transport, persists the new leaf+chain, and opportunistically refreshes the
// trusted roots (a CA rotation changes them).
func (r *Renewer) renewOnce(ctx context.Context) error {
	ctx, cancel := context.WithTimeout(ctx, renewAttemptTimeout)
	defer cancel()
	client, err := r.caClient()
	if err != nil {
		return err
	}
	id, err := r.Store.Load()
	if err != nil {
		return fmt.Errorf("load identity: %w", err)
	}

	var resp *api.SignResponse
	if !r.clock().Before(id.Leaf.NotAfter) {
		// Expired: mTLS cannot work, use the token path.
		// Token times are wall-clock: they are checked by the CA, unlike the
		// expiry decision above, which follows the renewer's clock seam.
		token, terr := renewToken(id, r.CAURL, time.Now())
		if terr != nil {
			return fmt.Errorf("build renew token: %w", terr)
		}
		r.logger().Warn("certificate expired; renewing with a renew-after-expiry token",
			"not_after", id.Leaf.NotAfter)
		resp, err = client.RenewWithTokenAndContext(ctx, token)
		if err != nil {
			return fmt.Errorf("renew after expiry (run 'filearr-agent reissue' if the CA refuses): %w", err)
		}
	} else {
		tr, terr := r.mtlsTransport()
		if terr != nil {
			return terr
		}
		// Ensure idle mTLS connections don't leak across renewals.
		defer closeIdle(tr)

		resp, err = client.RenewWithContext(ctx, tr)
		if err != nil {
			return fmt.Errorf("renew: %w", err)
		}
	}
	leaf, chain, err := certsFromSignResponse(resp)
	if err != nil {
		return err
	}
	if err := r.Store.SaveCertificate(leaf, chain); err != nil {
		return fmt.Errorf("persist renewed cert: %w", err)
	}
	// Best-effort root refresh; a failure here must not fail the renewal since
	// the leaf is already safely persisted.
	if err := r.refreshRoots(client); err != nil {
		r.logger().Warn("root refresh after renewal failed", "err", err)
	}
	if r.OnRenew != nil {
		r.OnRenew(leaf)
	}
	return nil
}

// RefreshRoots fetches and persists the CA roots. Exposed so a config-push
// "CA rotated" signal (P5-T3+) can trigger a refresh out of band of the renewal
// schedule (spike verdict 4).
func (r *Renewer) RefreshRoots(ctx context.Context) error {
	client, err := r.caClient()
	if err != nil {
		return err
	}
	return r.refreshRoots(client)
}

func (r *Renewer) refreshRoots(client RenewClient) error {
	resp, err := client.Roots()
	if err != nil {
		return fmt.Errorf("fetch roots: %w", err)
	}
	roots := make([]*x509.Certificate, 0, len(resp.Certificates))
	for _, c := range resp.Certificates {
		if c.Certificate != nil {
			roots = append(roots, c.Certificate)
		}
	}
	if len(roots) == 0 {
		return nil
	}
	return r.Store.SaveRoots(roots)
}

// renewToken builds step-ca's renew-after-expiry credential: a short-lived JWT
// signed by the agent's current key, carrying the (expired) leaf + chain in the
// x5cInsecure header. step-ca verifies the chain against its roots ignoring the
// validity window, checks the signature with the leaf's public key, and then
// applies the provisioner's allowRenewalAfterExpiry policy.
func renewToken(id *Identity, caURL string, now time.Time) (string, error) {
	signer, ok := id.Key.(crypto.Signer)
	if !ok {
		return "", fmt.Errorf("agent key type %T cannot sign", id.Key)
	}
	alg, err := jwsAlgorithm(signer)
	if err != nil {
		return "", err
	}
	x5c := make([]string, 0, 1+len(id.Chain))
	x5c = append(x5c, base64.StdEncoding.EncodeToString(id.Leaf.Raw))
	for _, c := range id.Chain {
		x5c = append(x5c, base64.StdEncoding.EncodeToString(c.Raw))
	}
	so := new(jose.SignerOptions)
	so.WithType("JWT")
	so.WithHeader(jose.HeaderKey(jose.X5cInsecureKey), x5c)
	sig, err := jose.NewSigner(jose.SigningKey{Algorithm: alg, Key: signer}, so)
	if err != nil {
		return "", err
	}
	jti := make([]byte, 16)
	if _, err := rand.Read(jti); err != nil {
		return "", err
	}
	claims := jose.Claims{
		ID:        hex.EncodeToString(jti),
		Issuer:    "step-ca-client/1.0",
		Subject:   id.Leaf.Subject.CommonName,
		Audience:  jose.Audience{renewAudience(caURL)},
		NotBefore: jose.NewNumericDate(now),
		IssuedAt:  jose.NewNumericDate(now),
		Expiry:    jose.NewNumericDate(now.Add(renewTokenTTL)),
	}
	return jose.Signed(sig).Claims(claims).CompactSerialize()
}

// renewAudience is the CA's renew endpoint, as step-ca lists it in its renew
// audiences (it compares with the port stripped).
func renewAudience(caURL string) string {
	return strings.TrimRight(caURL, "/") + "/1.0/renew"
}

func jwsAlgorithm(k crypto.Signer) (jose.SignatureAlgorithm, error) {
	switch pub := k.Public().(type) {
	case *ecdsa.PublicKey:
		switch pub.Curve {
		case elliptic.P256():
			return jose.ES256, nil
		case elliptic.P384():
			return jose.ES384, nil
		case elliptic.P521():
			return jose.ES512, nil
		}
		return "", fmt.Errorf("unsupported ECDSA curve %s", pub.Curve.Params().Name)
	case ed25519.PublicKey:
		return jose.EdDSA, nil
	case *rsa.PublicKey:
		return jose.RS256, nil
	}
	return "", fmt.Errorf("unsupported agent key type %T", k.Public())
}

func (r *Renewer) currentLeaf() (*x509.Certificate, error) {
	leaf, _, err := (&CertStore{Dir: r.Store.Dir}).loadCertChain()
	return leaf, err
}

// mtlsTransport builds the client transport that authenticates /renew: it
// presents the current leaf+key and trusts the persisted CA roots.
func (r *Renewer) mtlsTransport() (*http.Transport, error) {
	cert, err := r.Store.TLSCertificate()
	if err != nil {
		return nil, err
	}
	pool, err := r.Store.RootPool()
	if err != nil {
		return nil, err
	}
	return &http.Transport{
		TLSClientConfig: &tls.Config{
			Certificates: []tls.Certificate{cert},
			RootCAs:      pool,
			MinVersion:   tls.VersionTLS12,
		},
	}, nil
}

func (r *Renewer) caClient() (RenewClient, error) {
	if r.clientFactory != nil {
		return r.clientFactory(r.CAURL, r.RootSHA256)
	}
	// The client's own transport (used by Roots()) trusts the persisted roots
	// so it keeps working across a CA rotation, rather than pinning a single
	// possibly-stale root SHA.
	pool, err := r.Store.RootPool()
	if err != nil {
		return nil, err
	}
	tr := &http.Transport{
		TLSClientConfig:     &tls.Config{RootCAs: pool, MinVersion: tls.VersionTLS12},
		DialContext:         (&net.Dialer{Timeout: 15 * time.Second}).DialContext,
		TLSHandshakeTimeout: 15 * time.Second,
	}
	client, err := ca.NewClient(r.CAURL, ca.WithTransport(tr))
	if err != nil {
		return nil, fmt.Errorf("build CA client: %w", err)
	}
	return client, nil
}

// --- helpers ---------------------------------------------------------------

// applyJitter returns d scaled by a uniform random factor in [1-frac, 1+frac].
func applyJitter(d time.Duration, frac float64) time.Duration {
	if d <= 0 || frac <= 0 {
		return d
	}
	// rand.Float64() in [0,1) -> factor in [1-frac, 1+frac).
	factor := 1 - frac + 2*frac*mrand.Float64()
	return time.Duration(float64(d) * factor)
}

// nextBackoff doubles cur, capped at max.
func nextBackoff(cur, max time.Duration) time.Duration {
	next := cur * 2
	if next > max {
		return max
	}
	return next
}

// sleepCtx sleeps for d or until ctx is cancelled. Returns true if the full
// sleep elapsed, false if ctx was cancelled first.
func sleepCtx(ctx context.Context, d time.Duration) bool {
	if d <= 0 {
		select {
		case <-ctx.Done():
			return false
		default:
			return true
		}
	}
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-t.C:
		return true
	}
}

func closeIdle(tr *http.Transport) {
	if tr != nil {
		tr.CloseIdleConnections()
	}
}
