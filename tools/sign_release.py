"""Run locally, never on the web server. Keep private key outside the repository."""
import argparse,base64,hashlib,json,os
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization
p=argparse.ArgumentParser(); sub=p.add_subparsers(dest='cmd',required=True)
g=sub.add_parser('generate');g.add_argument('key');s=sub.add_parser('sign');s.add_argument('key');s.add_argument('product');s.add_argument('version');s.add_argument('package');a=p.parse_args()
if a.cmd=='generate':
    k=Ed25519PrivateKey.generate(); fd=os.open(a.key,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'wb') as f: f.write(k.private_bytes_raw())
    print('RELEASE_PUBLIC_KEY='+base64.b64encode(k.public_key().public_bytes_raw()).decode())
else:
    k=Ed25519PrivateKey.from_private_bytes(Path(a.key).read_bytes()); h=hashlib.sha256(); size=0
    with open(a.package,'rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''): h.update(chunk);size+=len(chunk)
    m=dict(product=a.product,version=a.version,sha256=h.hexdigest(),size=size,platform='windows-x64'); print(base64.b64encode(k.sign(json.dumps(m,sort_keys=True,separators=(',',':')).encode())).decode())
