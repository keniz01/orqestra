ui = false
disable_mlock = true

listener "tcp" {
  address       = "0.0.0.0:8200"
  tls_cert_file = "/openbao/tls/server.crt"
  tls_key_file  = "/openbao/tls/server.key"
}

storage "raft" {
  path    = "/openbao/data"
  node_id = "web01"
}

api_addr     = "https://openbao:8200"
cluster_addr = "https://openbao:8201"
