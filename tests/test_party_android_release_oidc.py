import time
import unittest
from types import SimpleNamespace
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from party_android_release_oidc import ISSUER,AUDIENCE,REPOSITORY,REF,WORKFLOW,HOTFIX_REF,HOTFIX_WORKFLOW,authorized

class ReleaseOIDCTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        cls.other=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        cls.keys=SimpleNamespace(get_jwk_set=lambda:SimpleNamespace(keys=[
            SimpleNamespace(key_id='test',algorithm_name='RS256',key=cls.key.public_key())]))
    def token(self, changes=None, key=None, kid='test'):
        now=int(time.time())
        claims=dict(iss=ISSUER,aud=AUDIENCE,sub='repo:'+REPOSITORY+':ref:'+REF,
            jti='test-id',iat=now,nbf=now-1,exp=now+300,repository=REPOSITORY,
            repository_id='1477951696',repository_owner_id='283131371',ref=REF,
            workflow_ref=WORKFLOW,event_name='push',runner_environment='github-hosted',sha='a'*40)
        claims.update(changes or {})
        return jwt.encode(claims,key or self.key,algorithm='RS256',headers={'kid':kid})
    def test_feature_hotfix_accepted_only_from_signed_workflow(self):
        claims={'ref':HOTFIX_REF,'workflow_ref':HOTFIX_WORKFLOW,
                'sub':'repo:'+REPOSITORY+':ref:'+HOTFIX_REF}
        self.assertTrue(authorized(self.token(claims),self.keys))
        self.assertTrue(authorized(self.token({**claims,'event_name':'workflow_dispatch'}),self.keys))
        for changed in (
            {'workflow_ref':WORKFLOW},
            {'ref':'refs/heads/another-feature'},
            {'workflow_ref':REPOSITORY+'/.github/workflows/other.yml@'+HOTFIX_REF},
            {'repository':'another-owner/SCM-Android'},
            {'event_name':'pull_request'},
        ):
            with self.subTest(changed=changed):
                self.assertFalse(authorized(self.token({**claims,**changed}),self.keys))

    def test_accept_only_release_workflow(self):
        self.assertTrue(authorized(self.token(),self.keys))
        self.assertTrue(authorized(self.token({'event_name':'workflow_dispatch'}),self.keys))
        for changes in ({'repository_id':'2'},{'repository_owner_id':'3'},
            {'ref':'refs/heads/test'},{'workflow_ref':'wrong'},{'event_name':'pull_request'},
            {'runner_environment':'self-hosted'},{'aud':'other'},{'iss':'https://example.org'},
            {'exp':int(time.time())-90}):
            with self.subTest(changes=changes):
                self.assertFalse(authorized(self.token(changes),self.keys))
        self.assertFalse(authorized(self.token(key=self.other),self.keys))
        self.assertFalse(authorized(self.token(kid='wrong'),self.keys))
        self.assertFalse(authorized('not a token',self.keys))
