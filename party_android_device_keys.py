"""Verification of installation-bound Android ECDSA P-256 device proofs.

Only a server-generated, persisted, unexpired, unused challenge may be passed
to verify_signature. Challenge consumption and authorization must occur in the
same transaction as the privileged action. This module alone grants no access.
"""
import base64
import hashlib
import re
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

PURPOSES = {'enroll','login','approve','deny','verify_code','revoke'}

class DeviceKeyError(ValueError):
    pass

def _decode(value, limit):
    if not isinstance(value,str) or not 1<=len(value)<=limit or not re.fullmatch(r'[A-Za-z0-9_-]+',value):
        raise DeviceKeyError('invalid_encoding')
    try:
        raw=base64.b64decode(value+'='*((-len(value))%4),altchars=b'-_',validate=True)
    except (ValueError,TypeError) as exc:
        raise DeviceKeyError('invalid_encoding') from exc
    if base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')!=value:
        raise DeviceKeyError('invalid_encoding')
    return raw

def load_public_key(encoded):
    raw=_decode(encoded,256)
    try:
        key=serialization.load_der_public_key(raw)
    except (ValueError,TypeError) as exc:
        raise DeviceKeyError('invalid_key') from exc
    if not isinstance(key,ec.EllipticCurvePublicKey) or not isinstance(key.curve,ec.SECP256R1):
        raise DeviceKeyError('invalid_curve')
    canonical=key.public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)
    if canonical!=raw:
        raise DeviceKeyError('invalid_key')
    return key,hashlib.sha256(canonical).hexdigest()

def challenge_payload(uid,generation,purpose,request_id,nonce,fingerprint):
    if type(uid) is not int or uid<=0 or uid>2**63-1:
        raise DeviceKeyError('invalid_identity')
    if not isinstance(generation,str) or not re.fullmatch(r'[A-Za-z0-9_-]{0,64}',generation):
        raise DeviceKeyError('invalid_generation')
    if not isinstance(purpose,str) or purpose not in PURPOSES:
        raise DeviceKeyError('invalid_purpose')
    for value,pattern in ((request_id,r'[0-9a-f]{32}'),(nonce,r'[A-Za-z0-9_-]{43}'),(fingerprint,r'[0-9a-f]{64}')):
        if not isinstance(value,str) or not re.fullmatch(pattern,value):
            raise DeviceKeyError('invalid_challenge')
    return '\n'.join(('SCM-DEVICE-V1',str(uid),generation,purpose,request_id,nonce,fingerprint)).encode('utf-8')

def verify_signature(encoded_key,encoded_signature,uid,generation,purpose,request_id,nonce,expected_fingerprint):
    key,fingerprint=load_public_key(encoded_key)
    if fingerprint!=expected_fingerprint:
        raise DeviceKeyError('device_mismatch')
    payload=challenge_payload(uid,generation,purpose,request_id,nonce,fingerprint)
    signature=_decode(encoded_signature,128)
    try:
        key.verify(signature,payload,ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature,ValueError) as exc:
        raise DeviceKeyError('invalid_signature') from exc
    return True
