"""totp_verify.py: check a 6-digit publish code (RFC 6238 TOTP, SHA-1, 30 s steps) against PUBLISH_TOTP_SEED.

env PUBLISH_TOTP_SEED=<base32> python -I -B tools/totp_verify.py CODE LAST_USED_STEP   prints the matched step; exit 1 if invalid

Accepts the current step and one step either side (clock drift). Refuses any step <= LAST_USED_STEP, so a code that
was already used (or an older one copied from a comment) can never publish twice. Standard library only.
"""
import base64, hashlib, hmac, os, struct, sys, time


def code_at(key, step):
    h = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def main():
    seed = os.environ.get("PUBLISH_TOTP_SEED", "").strip().replace(" ", "").upper()
    if not seed:
        sys.exit("REFUSED: PUBLISH_TOTP_SEED is not set")
    key = base64.b32decode(seed + "=" * (-len(seed) % 8))
    code, last = sys.argv[1].strip(), int(sys.argv[2] or 0)
    now = int(time.time()) // 30
    for step in (now - 1, now, now + 1):
        if hmac.compare_digest(code_at(key, step), code):
            if step <= last:
                sys.exit(f"REFUSED: code already used (step {step} <= last used {last})")
            print(step)
            return
    sys.exit("REFUSED: code does not match")


if __name__ == "__main__":
    main()
