// SPDX-License-Identifier: BSD-3-Clause

package magicsock

import (
	"context"
	"encoding/json"
	"net/netip"
	"os"
	"testing"
	"time"

	wgconn "github.com/tailscale/wireguard-go/conn"
	"tailscale.com/disco"
	"tailscale.com/net/batching"
	"tailscale.com/tailcfg"
	"tailscale.com/types/key"
)

func TestKSTPong(t *testing.T) {
	client, server := key.NewDisco(), key.NewDisco()
	dk := server.Public()
	shared := client.Shared(dk)
	tx := [12]byte{3, 7, 9}
	from := netip.MustParseAddrPort("10.23.40.110:53124")
	reply := func(peer key.DiscoPrivate, id [12]byte, src netip.AddrPort) []byte {
		p := &disco.Pong{TxID: id, Src: src}
		return append(dk.AppendTo([]byte(disco.Magic)), peer.Shared(client.Public()).Seal(p.AppendMarshal(nil))...)
	}
	valid := reply(server, tx, from)
	if !kstValidPong(valid, dk, shared, tx, from) {
		t.Fatal("correct response rejected")
	}
	for name, packet := range map[string][]byte{
		"forged-header":     reply(key.NewDisco(), tx, from),
		"old-challenge":     reply(server, [12]byte{4}, from),
		"translated-source": reply(server, tx, netip.MustParseAddrPort("10.23.40.1:53124")),
		"translated-port":   reply(server, tx, netip.MustParseAddrPort("10.23.40.110:53125")),
		"truncated":         valid[:len(valid)-1], "empty": nil,
	} {
		t.Run(name, func(t *testing.T) {
			if kstValidPong(packet, dk, shared, tx, from) {
				t.Fatal("accepted invalid pong")
			}
		})
	}
}

// Run the two roles only in separate, disposable network namespaces. They
// exchange freshly generated PUBLIC node/disco keys in place of a control
// server. The responder is the real, unmodified upstream UDP receive path.
func TestKSTIsolated(t *testing.T) {
	role := os.Getenv("KST_ISOLATED_ROLE")
	if role != "sender" && role != "receiver" {
		t.Skip("requires isolated veth pair")
	}
	peerRole := "receiver"
	if role == "receiver" {
		peerRole = "sender"
	}
	conn, _ := newTestConnAndRegistry(t, func(o *Options) { o.Port = 41641 })
	private := key.NewNode()
	if err := conn.SetPrivateKey(private); err != nil {
		t.Fatal(err)
	}
	conn.SetNetworkUp(true)
	self := tailcfg.Node{ID: 1, Key: private.Public(), DiscoKey: conn.DiscoPublicKey()}
	if role == "receiver" {
		self.ID = 2
	}
	b, err := json.Marshal(self)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(role+".tmp", b, 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(role+".tmp", role+".json"); err != nil {
		t.Fatal(err)
	}
	wait := func(name string) []byte {
		for range 400 {
			if data, err := os.ReadFile(name); err == nil {
				return data
			}
			time.Sleep(25 * time.Millisecond)
		}
		t.Fatalf("timeout waiting for %s", name)
		return nil
	}
	var peer tailcfg.Node
	if err := json.Unmarshal(wait(peerRole+".json"), &peer); err != nil {
		t.Fatal(err)
	}
	conn.SetNetworkMap(self.View(), []tailcfg.NodeView{peer.View()})
	if role == "receiver" {
		fns, port, err := conn.Bind().Open(0)
		if err != nil || port != 41641 {
			t.Fatalf("bind: %v port=%v", err, port)
		}
		go func() {
			slab := make([]byte, batching.ReadSlabMultiple)
			packets := make([]wgconn.ReceivedPacket, batching.MinimumReadBatchSize)
			for {
				if _, err := fns[0](slab, packets); err != nil {
					return
				}
			}
		}()
		if err := os.WriteFile("ready", nil, 0600); err != nil {
			t.Fatal(err)
		}
		wait("done")
		return
	}
	wait("ready")
	defer os.WriteFile("done", nil, 0600)
	ep := netip.MustParseAddrPort("10.23.40.21:41641")
	addr := netip.MustParseAddr("10.23.40.110")
	lan := NewKSTLANProbe("wlan0", addr, ep)
	defer lan.Close()
	probe := func(n tailcfg.Node) bool {
		return lan.Check(context.Background(), conn, n.Key, n.DiscoKey)
	}
	if !probe(peer) {
		t.Fatal("genuine upstream peer did not validate")
	}
	t.Log("PASS authenticated non-gateway peer")
	initial := lan.socket.LocalAddr().String()
	bad := NewKSTLANProbe("absent0", addr, ep)
	defer bad.Close()
	if bad.Check(context.Background(), conn, peer.Key, peer.DiscoKey) {
		t.Fatal("unbound fallback")
	}
	other := peer
	other.DiscoKey = key.NewDisco().Public()
	conn.SetNetworkMap(self.View(), []tailcfg.NodeView{other.View()})
	if probe(other) {
		t.Fatal("accepted wrong key for same IP")
	}
	t.Log("PASS same IP, wrong expected key rejected")
	conn.SetNetworkMap(self.View(), []tailcfg.NodeView{peer.View()})
	if !probe(peer) || initial != lan.socket.LocalAddr().String() {
		t.Fatal("failed to revalidate after key swap")
	}
	t.Log("PASS correct key validated again")
}
