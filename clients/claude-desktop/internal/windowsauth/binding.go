package windowsauth

import (
	"crypto/sha256"
	"crypto/sha512"
	"crypto/x509"
	"encoding/binary"
	"errors"
)

// endpointBinding implements RFC 5929 tls-server-end-point in the SSPI
// SEC_CHANNEL_BINDINGS wire layout (eight little-endian uint32 fields).
func endpointBinding(cert *x509.Certificate) ([]byte, error) {
	var digest []byte
	switch cert.SignatureAlgorithm {
	case x509.MD5WithRSA, x509.SHA1WithRSA, x509.DSAWithSHA1, x509.ECDSAWithSHA1,
		x509.SHA256WithRSA, x509.SHA256WithRSAPSS, x509.DSAWithSHA256, x509.ECDSAWithSHA256:
		sum := sha256.Sum256(cert.Raw)
		digest = sum[:]
	case x509.SHA384WithRSA, x509.SHA384WithRSAPSS, x509.ECDSAWithSHA384:
		sum := sha512.Sum384(cert.Raw)
		digest = sum[:]
	case x509.SHA512WithRSA, x509.SHA512WithRSAPSS, x509.ECDSAWithSHA512:
		sum := sha512.Sum512(cert.Raw)
		digest = sum[:]
	default:
		return nil, errors.New("unsupported TLS certificate signature for Windows channel binding")
	}
	application := append([]byte("tls-server-end-point:"), digest...)
	binding := make([]byte, 32+len(application))
	binary.LittleEndian.PutUint32(binding[24:], uint32(len(application)))
	binary.LittleEndian.PutUint32(binding[28:], 32)
	copy(binding[32:], application)
	return binding, nil
}
