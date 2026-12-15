// Local-only test control plane; never authenticates real accounts.
package main

import (
	"encoding/json"
	"fmt"
	"log"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"os"
	"strings"
	"sync"
	"tailscale.com/derp/derpserver"
	"tailscale.com/disco"
	"tailscale.com/net/stun"
	"tailscale.com/tailcfg"
	"tailscale.com/tstest/integration/testcontrol"
	"tailscale.com/types/key"

	"go4.org/mem"
)

const (
	discoHeaderLen = len(disco.Magic) + key.DiscoPublicRawLen
	lanPeerAddr    = "100.64.99.21/32"
	lanPeerPort    = "10.23.40.21:41641"
)

type lanResponder struct {
	conn  *net.UDPConn
	good  key.DiscoPrivate
	wrong key.DiscoPrivate

	mu       sync.Mutex
	active   key.DiscoPrivate
	usingBad bool
	pings    uint64
	pongs    uint64
	badOpens uint64
}

func newLANResponder() (*lanResponder, error) {
	good := key.NewDisco()
	wrong := key.NewDisco()
	for wrong.Public() == good.Public() {
		wrong = key.NewDisco()
	}
	conn, err := net.ListenUDP("udp4", net.UDPAddrFromAddrPort(netip.MustParseAddrPort(lanPeerPort)))
	if err != nil {
		return nil, err
	}
	// Start in the wrong-key state so the harness can verify that table 52
	// retains the remote subnet routes while the overlapping LAN prefix is
	// not yet claimed locally.
	return &lanResponder{conn: conn, good: good, wrong: wrong, active: wrong, usingBad: true}, nil
}

func (r *lanResponder) setGood(good bool) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.usingBad = !good
	if good {
		r.active = r.good
	} else {
		r.active = r.wrong
	}
	state := "good"
	if !good {
		state = "wrong"
	}
	log.Printf("kst-lan: responder disco key switched to %s (%s)", state, r.active.Public().ShortString())
}

func (r *lanResponder) status() map[string]any {
	r.mu.Lock()
	defer r.mu.Unlock()
	state := "good"
	if r.usingBad {
		state = "wrong"
	}
	return map[string]any{
		"key":          state,
		"good_disco":   r.good.Public().String(),
		"active_disco": r.active.Public().String(),
		"wrong_disco":  r.wrong.Public().String(),
		"pings":        r.pings,
		"pongs":        r.pongs,
		"bad_opens":    r.badOpens,
	}
}

func (r *lanResponder) serve() {
	defer r.conn.Close()
	buf := make([]byte, 2048)
	for {
		n, from, err := r.conn.ReadFromUDPAddrPort(buf)
		if err != nil {
			return
		}
		if n < discoHeaderLen || !disco.LooksLikeDiscoWrapper(buf[:n]) {
			continue
		}
		senderRaw, ok := disco.Source(buf[:n])
		if !ok {
			continue
		}
		sender := key.DiscoPublicFromRaw32(mem.B(senderRaw))

		r.mu.Lock()
		priv := r.active
		r.mu.Unlock()

		shared := priv.Shared(sender)
		plain, ok := shared.Open(buf[discoHeaderLen:n])
		if !ok {
			r.mu.Lock()
			r.badOpens++
			r.mu.Unlock()
			continue
		}
		m, err := disco.Parse(plain)
		ping, ok := m.(*disco.Ping)
		if err != nil || !ok {
			continue
		}
		r.mu.Lock()
		r.pings++
		r.mu.Unlock()

		from = netip.AddrPortFrom(from.Addr().Unmap(), from.Port())
		pong := &disco.Pong{TxID: ping.TxID, Src: from}
		reply := priv.Public().AppendTo([]byte(disco.Magic))
		reply = append(reply, shared.Seal(pong.AppendMarshal(nil))...)
		if _, err := r.conn.WriteToUDPAddrPort(reply, from); err != nil {
			continue
		}
		r.mu.Lock()
		r.pongs++
		r.mu.Unlock()
	}
}

func setupLANPeer(s *testcontrol.Server, r *lanResponder) (*tailcfg.Node, []netip.Prefix, error) {
	known := make(map[key.NodePublic]bool)
	for _, n := range s.AllNodes() {
		known[n.Key] = true
	}
	s.AddFakeNode()
	var peer *tailcfg.Node
	for _, n := range s.AllNodes() {
		if !known[n.Key] {
			if peer != nil {
				return nil, nil, fmt.Errorf("AddFakeNode added multiple nodes")
			}
			peer = n
		}
	}
	if peer == nil {
		return nil, nil, fmt.Errorf("AddFakeNode added no node")
	}

	routes := []netip.Prefix{
		netip.MustParsePrefix("10.23.40.0/24"),
		netip.MustParsePrefix("192.168.8.0/24"),
	}
	if os.Getenv("KST_TEST_LAN_EXIT") == "1" {
		routes = append(routes,
			netip.MustParsePrefix("0.0.0.0/0"),
			netip.MustParsePrefix("::/0"),
		)
	}

	addr := []netip.Prefix{netip.MustParsePrefix(lanPeerAddr)}
	online := true
	peer.Name = "lanpeer.fixture."
	peer.Addresses = addr
	peer.AllowedIPs = append([]netip.Prefix(nil), addr...)
	peer.Endpoints = []netip.AddrPort{netip.MustParseAddrPort(lanPeerPort)}
	peer.DiscoKey = r.good.Public()
	peer.HomeDERP = 1
	peer.MachineAuthorized = true
	peer.Online = &online
	peer.Hostinfo = (&tailcfg.Hostinfo{OS: "linux", Hostname: "lanpeer"}).View()
	s.UpdateNode(peer)
	s.SetSubnetRoutes(peer.Key, routes)
	return s.Node(peer.Key), routes, nil
}

func main() {
	var lan *lanResponder
	var lanPeer *tailcfg.Node
	var lanRoutes []netip.Prefix
	if os.Getenv("KST_TEST_LAN") == "1" {
		var err error
		lan, err = newLANResponder()
		if err != nil {
			log.Fatalf("kst-lan responder: %v", err)
		}
		go lan.serve()
	}

	udp, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.ParseIP("192.0.2.2"), Port: 13478})
	if err != nil {
		log.Fatal(err)
	}
	go func() {
		buf := make([]byte, 2048)
		for {
			n, a, e := udp.ReadFromUDPAddrPort(buf)
			if e != nil {
				return
			}
			id, e := stun.ParseBindingRequest(buf[:n])
			if e == nil {
				udp.WriteToUDPAddrPort(stun.Response(id, a), a)
			}
		}
	}()
	d := derpserver.New(key.NewNode(), log.Printf)
	hs := httptest.NewUnstartedServer(derpserver.Handler(d))
	hs.Listener.Close()
	hs.Listener, err = net.Listen("tcp", "192.0.2.2:18082")
	if err != nil {
		log.Fatal(err)
	}
	hs.StartTLS()
	defer hs.Close()
	dm := &tailcfg.DERPMap{Regions: map[tailcfg.DERPRegionID]*tailcfg.DERPRegion{1: {RegionID: 1, RegionCode: "fixture", Nodes: []*tailcfg.DERPNode{{Name: "fixture", RegionID: 1, HostName: "192.0.2.2", IPv4: "192.0.2.2", IPv6: "none", DERPPort: 18082, STUNPort: 13478, STUNTestIP: "192.0.2.2", InsecureForTests: true}}}}}
	s := &testcontrol.Server{ExplicitBaseURL: "http://kst-issue1.invalid:18081", RequireAuth: true, DERPMap: dm}
	if lan != nil {
		lanPeer, lanRoutes, err = setupLANPeer(s, lan)
		if err != nil {
			log.Fatalf("kst-lan peer: %v", err)
		}
		log.Printf("kst-lan: fake peer node=%s disco=%s endpoint=%s routes=%v", lanPeer.Key.String(), lanPeer.DiscoKey.String(), lanPeerPort, lanRoutes)
	}
	handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/health" {
			w.WriteHeader(200)
			return
		}
		if strings.HasPrefix(r.URL.Path, "/auth/") {
			if s.CompleteAuth(r.URL.Path) {
				w.WriteHeader(200)
			} else {
				http.Error(w, "invalid test auth", 400)
			}
			return
		}
		if strings.HasPrefix(r.URL.Path, "/lan/") {
			if lan == nil || lanPeer == nil {
				http.Error(w, "LAN harness not enabled", http.StatusNotFound)
				return
			}
			switch r.URL.Path {
			case "/lan/disco-key":
				if r.Method == http.MethodPost || r.Method == http.MethodGet {
					keyParam := r.URL.Query().Get("key")
					if keyParam == "" {
						keyParam = r.URL.Query().Get("state")
					}
					if keyParam != "" {
						switch keyParam {
						case "good", "right", "ok":
							lan.setGood(true)
						case "wrong", "bad":
							lan.setGood(false)
						default:
							http.Error(w, "key must be good or wrong", http.StatusBadRequest)
							return
						}
					}
				} else {
					http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
					return
				}
				writeJSON(w, lan.status())
				return
			case "/lan/status":
				st := lan.status()
				st["peer_node"] = lanPeer.Key.String()
				st["peer_disco"] = lanPeer.DiscoKey.String()
				st["peer_endpoint"] = lanPeer.Endpoints[0].String()
				rs := make([]string, 0, len(lanRoutes))
				for _, p := range lanRoutes {
					rs = append(rs, p.String())
				}
				st["peer_routes"] = rs
				writeJSON(w, st)
				return
			default:
				http.NotFound(w, r)
				return
			}
		}
		s.ServeHTTP(w, r)
	})
	log.Fatal(http.ListenAndServe("192.0.2.2:18081", handler))
}

func writeJSON(w http.ResponseWriter, v any) {
	w.Header().Set("Content-Type", "application/json")
	json.NewEncoder(w).Encode(v)
}
