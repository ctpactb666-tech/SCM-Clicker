"""GitHub Actions workload identity for private Android release staging only."""
import logging
import re
import time
import jwt

ISSUER = 'https://token.actions.githubusercontent.com'
AUDIENCE = 'scm-party-android-candidate:1477951696'
REPOSITORY = 'ctpactb666-tech/SCM-Android'
REF = 'refs/heads/main'
WORKFLOW = REPOSITORY + '/.github/workflows/android-release-gate.yml@' + REF
# The signed feature hotfix pipeline may stage a PRIVATE owner candidate only.
# It cannot publish a public release or mint an SCM user access token.
HOTFIX_REF = 'refs/heads/feature/scm-159-device-fixes'
HOTFIX_WORKFLOW = REPOSITORY + '/.github/workflows/android-release.yml@' + HOTFIX_REF
# Only the public key set at the fixed issuer is trusted. Never use a token-provided URL.
KEYS = jwt.PyJWKClient(ISSUER+'/.well-known/jwks',cache_jwk_set=True,lifespan=300,timeout=8)
log = logging.getLogger(__name__)

def claims_allowed(claims, now):
    return (
        claims.get('repository') == REPOSITORY
        and str(claims.get('repository_id')) == '1477951696'
        and str(claims.get('repository_owner_id')) == '283131371'
        and (
            (claims.get('ref') == REF and claims.get('workflow_ref') == WORKFLOW)
            or (claims.get('ref') == HOTFIX_REF and claims.get('workflow_ref') == HOTFIX_WORKFLOW)
        )
        and claims.get('event_name') in ('push','workflow_dispatch')
        and claims.get('runner_environment') == 'github-hosted'
        and re.fullmatch(r'[0-9a-f]{40}',str(claims.get('sha',''))) is not None
        and type(claims.get('iat')) is int and type(claims.get('exp')) is int
        and 0 < claims['exp']-claims['iat'] <= 600
        and claims['iat'] <= now+30 and now-claims['iat'] <= 630
    )

def authorized(token, keys=None, now=None):
    if not isinstance(token,str) or len(token)>16384 or token.count('.')!=2:
        return False
    try:
        header=jwt.get_unverified_header(token)
        kid=header.get('kid')
        if header.get('alg')!='RS256' or not isinstance(kid,str) or not 1<=len(kid)<=128:
            return False
        # Unknown keys fail closed; do not force a network refresh for arbitrary token kids.
        keyset=(keys or KEYS).get_jwk_set()
        matches=[key for key in keyset.keys if key.key_id==kid and key.algorithm_name=='RS256']
        if len(matches)!=1: return False
        claims=jwt.decode(token,matches[0].key,algorithms=['RS256'],issuer=ISSUER,
            audience=AUDIENCE,leeway=30,options={'require':['exp','iat','nbf','iss','aud','sub','jti']})
        return claims_allowed(claims,time.time() if now is None else now)
    except Exception as exc:
        # JWTs and exception messages are deliberately excluded from logs.
        log.warning('GitHub candidate identity rejected (%s)',type(exc).__name__)
        return False
