"""Generated tool table, split by product domain."""
SPEC_VERSION = '4.0.0'
from . import account_billing, ai_media, dns, intel_radar, misc, network, security_waf, ssl_certs, storage_data, workers_pages, zero_trust_access, zones_settings
OPS = [
    *account_billing.OPS,
    *ai_media.OPS,
    *dns.OPS,
    *intel_radar.OPS,
    *misc.OPS,
    *network.OPS,
    *security_waf.OPS,
    *ssl_certs.OPS,
    *storage_data.OPS,
    *workers_pages.OPS,
    *zero_trust_access.OPS,
    *zones_settings.OPS,
]
