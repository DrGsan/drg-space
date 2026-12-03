"""Explicit registration policy, optional member enrollment and one-use recovery links."""
from app.i18n import message as localized_message
from app.passkeys import clear_passkeys
import hashlib,json,secrets
from app.http import Router,Request,Response
from pydantic import BaseModel,Field,ConfigDict,StrictBool,model_validator
from app.passwords import PASSWORD_REQUIRES_FACTOR,clear_enrollment,set_password_mode,validate_password_choice
from app.modules.account_security import begin_enrollment,verify_account_factor

INVITE_SECONDS=7*86400
RESET_SECONDS=3600

def registration_open(c):
    row=c.execute("SELECT value FROM app_settings WHERE key='registration'").fetchone()
    return bool(row and json.loads(row[0]).get('enabled') is True)

class Policy(BaseModel):
    model_config=ConfigDict(extra='forbid')
    enabled:StrictBool
    admin_password:str|None=Field(default=None,min_length=1,max_length=256)
class Proof(BaseModel):
    admin_password:str|None=Field(default=None,min_length=1,max_length=256)
class ResetTicket(BaseModel):
    token:str=Field(min_length=40,max_length=100)

class Reset(ResetTicket):
    password:str=Field(min_length=8,max_length=256)
    require_2fa:StrictBool=False
    code:str=Field(default='',max_length=100)
    password_hint:str=Field(default='',max_length=200)

    @model_validator(mode='after')
    def validate_password(self):
        validate_password_choice(self.password,self.require_2fa)
        return self

def create_registration_router(db,session,owner,tokens,protection,check_password,hash_password,cipher,now,fail,public_url,admin_access):
    r=Router()
    def proof(request,password):
        return admin_access.proof(request,password)
    @r.get('/api/admin/registration')
    def policy(request:Request):
        admin_access.require(request)
        with db() as c:return {'enabled':registration_open(c),'invite_seconds':INVITE_SECONDS}
    @r.put('/api/admin/registration')
    def change(data:Policy,request:Request):
        proof(request,data.admin_password)
        with db() as c:c.execute("INSERT INTO app_settings VALUES('registration',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(json.dumps({'enabled':data.enabled}),))
        return {'enabled':data.enabled}
    @r.post('/api/2fa/skip')
    def skip(request:Request,response:Response):
        s=session(request)
        if s['reset_enrollment']:fail(403,localized_message('passwordRequires2Fa'))
        if s['role'] in ('owner','admin'):fail(403,localized_message('initialAdministratorSetupRequires2Fa'))
        if s['stage']!='enrollment' or s['totp']:fail(409,localized_message('thereIsNoSettingThatCanBeSkipped'))
        with db() as c:
            c.execute('BEGIN IMMEDIATE');u=c.execute('SELECT * FROM users WHERE id=?',(s['user_id'],)).fetchone()
            settings=json.loads(u['settings'])
            if settings.get(PASSWORD_REQUIRES_FACTOR):fail(403,localized_message('passwordRequires2Fa'))
            clear_enrollment(settings);settings['_two_factor_disabled']=True
            c.execute('UPDATE users SET settings=? WHERE id=?',(json.dumps(settings),s['user_id']))
            if not c.execute('DELETE FROM sessions WHERE token=?',(s['token'],)).rowcount:fail(401,localized_message('sessionAlreadyUsed'))
            from app.registration_invites import complete
            friendship=complete(c,s['user_id'],now(),fail)
            csrf=tokens.issue(response,s['user_id'],True,connection=c)
        return {'csrf':csrf,**({'invitation_friendship':friendship} if friendship else {})}
    @r.post('/api/admin/users/{uid}/password-reset')
    def reset_link(uid:str,data:Proof,request:Request):
        s=proof(request,data.admin_password)
        token=secrets.token_urlsafe(32)
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            from app.site_roles import managed_user
            managed_user(c,uid,s,now(),fail)
            if uid==s['user_id']:fail(422,localized_message('changeYourPasswordInTheSecuritySection'))
            from app.secret_vault import prevent_factor_reset
            prevent_factor_reset(c,uid,fail)
            stamp=now()
            expires=stamp+RESET_SECONDS
            c.execute('DELETE FROM password_resets WHERE user_id=? OR expires<=?',(uid,stamp))
            c.execute('INSERT INTO password_resets VALUES(?,?,?,?)',(tokens.digest(token),uid,expires,stamp))
        return {'url':public_url+'/reset-password/'+token,'expires':expires}

    def reset_ticket(c, token):
        return c.execute('SELECT user_id FROM password_resets WHERE token=? AND expires>?',(tokens.digest(token),now())).fetchone()

    @r.post('/api/password-reset/status')
    def reset_status(data:ResetTicket,request:Request):
        protection.rate(request,'password-reset-status',30)
        with db() as c:
            return {'available':reset_ticket(c,data.token) is not None}

    @r.post('/api/password-reset')
    def reset(data:Reset,request:Request,response:Response):
        protection.rate(request,'password-reset',20)
        with db() as c:
            c.execute('BEGIN IMMEDIATE');ticket=reset_ticket(c,data.token)
            if not ticket:fail(403,localized_message('linkUsedOrExpired'))
            from app.secret_vault import prevent_factor_reset
            prevent_factor_reset(c,ticket['user_id'],fail)
            u=c.execute('SELECT * FROM users WHERE id=?',(ticket['user_id'],)).fetchone();settings=json.loads(u['settings'])
            preserve_factor = bool(u['totp'] and (data.require_2fa or settings.get(PASSWORD_REQUIRES_FACTOR)))
            if preserve_factor:
                if not data.code:
                    return {'factor_required':True}
                if not verify_account_factor(c,u,data.code,cipher,now):
                    fail(403,localized_message('invalidOrAlreadyUsedCode'))
            hashed=hash_password(data.password)
            if data.require_2fa and not preserve_factor:
                pending = settings.get('_pending_password')
                if pending and pending.get('reset') and settings.get('_pending_session'):
                    c.execute("DELETE FROM sessions WHERE token=? AND user_id=? AND stage='enrollment'",(settings['_pending_session'],u['id']))
                csrf=tokens.issue(response,u['id'],True,connection=c,reset_enrollment=True)
                session_token=c.execute('SELECT token FROM sessions WHERE user_id=? AND csrf=?',(u['id'],csrf)).fetchone()[0]
                enrollment=begin_enrollment(c,u,session_token,cipher,now(),pending_password={
                    'hash':hashed,'hint':data.password_hint,'reset':tokens.digest(data.token),
                })
                return {'csrf':csrf,'enrollment':enrollment}
            clear_passkeys(c,u['id'])
            clear_enrollment(settings)
            set_password_mode(settings,data.require_2fa,data.password_hint)
            c.execute('DELETE FROM sessions WHERE user_id=?',(u['id'],))
            c.execute('DELETE FROM password_resets WHERE user_id=?',(u['id'],))
            if preserve_factor:
                c.execute('UPDATE users SET password=?,settings=? WHERE id=?',(hashed,json.dumps(settings),u['id']))
                csrf=tokens.issue(response,u['id'],True,connection=c)
                return {'csrf':csrf,'needs_enrollment':False}
            if u['totp']:settings['_previous_totp_hash']=hashlib.sha256(cipher.decrypt(u['totp'].encode())).hexdigest()
            settings.pop('_two_factor_disabled',None)
            c.execute('UPDATE users SET password=?,totp=NULL,last_counter=-1,settings=? WHERE id=?',(hashed,json.dumps(settings),u['id']))
            c.execute('DELETE FROM recovery_codes WHERE user_id=?',(u['id'],))
            csrf=tokens.issue(response,u['id'],True,connection=c)
        return {'csrf':csrf,'needs_enrollment':True}
    @r.get('/api/password-hint')
    def hint(request:Request):
        protection.rate(request,'password-hint',20)
        grant=tokens.decode(request.cookies.get('drg_hint',''),'password-hint');ip=protection.ip(request)
        if grant.get('ip')!=tokens.digest(ip):fail(403,localized_message('requestHelpInTheSameBrowser'))
        target=grant.get('login','')
        with db() as c:
            failures=c.execute('SELECT COUNT(*) FROM auth_failures WHERE key=? AND stamp>?',(protection.key(ip,'login',target),now()-protection.window)).fetchone()[0]
            if failures<3:fail(403,localized_message('hintAvailableAfterThreeIncorrectAttempts'))
            u=c.execute('SELECT settings FROM users WHERE login=?',(target,)).fetchone()
        return {'hint':json.loads(u[0]).get('_password_hint','') if u else ''}
    return r
