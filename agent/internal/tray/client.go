package tray

// client.go is the tray's side of the pipe.

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"time"

	"github.com/filearr/filearr/agent/internal/localapi"
)

const (
	clientTimeout = 5 * time.Second
	maxReply      = 1 << 20
)

// Client talks to the service. Every request has a connection of its own, so
// the owner of the pipe is checked each time. When the service refuses a
// request, the error is a *localapi.Refusal.
type Client struct{ http *http.Client }

func newClient(dial func(context.Context) (net.Conn, error)) *Client {
	return &Client{http: &http.Client{
		Timeout: clientTimeout,
		Transport: &http.Transport{ // without Proxy: the environment has no say
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				ctx, cancel := context.WithTimeout(ctx, clientTimeout)
				defer cancel()
				return dial(ctx)
			},
			DisableKeepAlives: true,
		},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}}
}

// Status asks for the state of the agent.
func (c *Client) Status(ctx context.Context) (Status, error) {
	var st Status
	err := c.call(ctx, http.MethodGet, pathStatus, nil, &st)
	return st, err
}

// Do asks for pause, resume, scan or inventory and returns the text for the
// notice.
func (c *Client) Do(ctx context.Context, a localapi.Action) (string, error) {
	var path string
	var body any
	switch a {
	case localapi.ActionPause, localapi.ActionResume:
		paused := a == localapi.ActionPause
		path, body = pathPause, pauseRequest{Paused: &paused}
	case localapi.ActionScan:
		path = pathScan
	case localapi.ActionInventory:
		path = pathInventory
	default:
		return "", fmt.Errorf("the service has no request for %q", a)
	}
	var reply noticeReply
	err := c.call(ctx, http.MethodPost, path, body, &reply)
	return reply.Notice, err
}

// PageLink asks for a link that opens the page signed in, once and within 60
// seconds. tab is "controls" or "logs".
func (c *Client) PageLink(ctx context.Context, tab string) (string, error) {
	var reply linkReply
	err := c.call(ctx, http.MethodPost, pathPage, pageRequest{Tab: tab}, &reply)
	if err == nil && reply.Link == "" {
		err = errors.New("the service sent no link")
	}
	return reply.Link, err
}

// call sends in, if any, and reads the answer into out. Its errors never quote
// an answer, which could hold a link.
func (c *Client) call(ctx context.Context, method, path string, in, out any) error {
	var body io.Reader
	if in != nil {
		b, err := json.Marshal(in)
		if err != nil {
			return err
		}
		body = bytes.NewReader(b)
	}
	req, err := http.NewRequestWithContext(ctx, method, "http://filearr-agent"+path, body)
	if err != nil {
		return err
	}
	resp, err := c.http.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	dec := json.NewDecoder(io.LimitReader(resp.Body, maxReply))
	if resp.StatusCode == http.StatusOK {
		if err := dec.Decode(out); err != nil {
			return fmt.Errorf("unreadable answer from the service to %s", path)
		}
		return nil
	}
	var refusal refusalReply
	if err := dec.Decode(&refusal); err != nil || refusal.Code == "" || resp.StatusCode < 400 {
		return fmt.Errorf("unexpected answer %d from the service to %s", resp.StatusCode, path)
	}
	return &localapi.Refusal{
		Status: resp.StatusCode, Code: refusal.Code, Message: refusal.Error, Keys: refusal.Keys,
	}
}
