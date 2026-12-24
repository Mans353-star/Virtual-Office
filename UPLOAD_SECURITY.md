# Upload security requirements

Mintora validates file signatures before storage and scans uploaded files through ClamAV.

## Production

Production defaults to `MINTORA_UPLOAD_SCAN_MODE=required`. Install ClamAV and its virus definitions, ensure `clamscan` is available to the application process, then keep required mode enabled. The app refuses uploads if the scanner is unavailable, times out, errors, or detects malware.

Example environment:
```env
MINTORA_ENV=production
MINTORA_UPLOAD_SCAN_MODE=required
# Optional absolute binary path:
# MINTORA_CLAMSCAN_BIN=/usr/bin/clamscan
```

## Development

Development defaults to optional scanning. If ClamAV is not installed, the upload is marked unscanned and signature validation still applies. To test scanner integration, install ClamAV or set `MINTORA_CLAMSCAN_BIN` to a test-compatible scanner executable. Do not disable scanning in production.

The scanner is invoked with an argument array (no shell), a 30-second timeout, and a fail-closed response for scanner errors. Rejected files are removed before any attachment database row is created.
