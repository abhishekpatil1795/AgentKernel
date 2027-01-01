"""Local account authentication. Tokens are opaque, expiring, hashed at rest."""
import hashlib
import hmac
import secrets
import sqlite3
import time
from dataclasses import dataclass
from .store import DomainError,Store,id_,row,audit

@dataclass(frozen=True)
class Principal:
    tenant_id:str
    user_id:str
    role:str
    scopes:tuple[str,...]=()
    api_key:bool=False

PASSWORD_ITERATIONS=600_000
LEGACY_ITERATIONS=310_000

def password_hash(password:str,salt:bytes|None=None) -> str:
    salt=salt or secrets.token_bytes(16)
    derived=hashlib.pbkdf2_hmac("sha256",password.encode(),salt,PASSWORD_ITERATIONS)
    return f"pbkdf2_sha256:{PASSWORD_ITERATIONS}:{salt.hex()}:{derived.hex()}"

def check_password(password:str,stored:str)->bool:
    try:
        parts=stored.split(":")
        if len(parts)==2:
            salt_hex,digest_hex=parts
            iterations=LEGACY_ITERATIONS
        elif len(parts)==4 and parts[:2]==["pbkdf2_sha256",str(PASSWORD_ITERATIONS)]:
            _,_,salt_hex,digest_hex=parts
            iterations=PASSWORD_ITERATIONS
        else:
            return False
        salt,digest=bytes.fromhex(salt_hex),bytes.fromhex(digest_hex)
        if len(salt)!=16 or len(digest)!=32: return False
        derived=hashlib.pbkdf2_hmac("sha256",password.encode(),salt,iterations)
        return hmac.compare_digest(digest,derived)
    except (TypeError,ValueError):
        return False

def session(db,p:Principal)->dict:
    db.execute("DELETE FROM sessions WHERE expires_at<=?",(time.time(),))
    token=secrets.token_urlsafe(32)
    db.execute("INSERT INTO sessions VALUES(?,?,?,?)",(hashlib.sha256(token.encode()).hexdigest(),p.tenant_id,p.user_id,time.time()+43200))
    return {"token":token,"tenant_id":p.tenant_id,"user_id":p.user_id,"role":p.role}

def register(store:Store,org:str,username:str,password:str)->dict:
    t,u=id_(),id_()
    pw=password_hash(password)
    try:
        with store.tx() as db:
            if getattr(store,"hosted",False) and db.execute("SELECT count(*) FROM tenants").fetchone()[0]>=100:
                raise DomainError(429,"Hosted demo workspace limit reached")
            db.execute("INSERT INTO tenants(id,name) VALUES(?,?)",(t,org.casefold()))
            db.execute("INSERT INTO users VALUES(?,?,?,?,?)",(t,u,username.casefold(),pw,"owner"))
            audit(db,t,"tenant.created",actor=u)
            return session(db,Principal(t,u,"owner"))
    except sqlite3.IntegrityError as exc:
        raise DomainError(409,"Organization already exists") from exc

def login(store:Store,org:str,username:str,password:str)->dict:
    with store.read() as db:
        user=db.execute("SELECT u.* FROM users u JOIN tenants t ON t.id=u.tenant_id WHERE t.name=? AND u.username=?",(org.casefold(),username.casefold())).fetchone()
    # Perform a KDF even for missing accounts.
    if not user:
        password_hash(password,b"\x00"*16)
        raise DomainError(401,"Invalid credentials")
    if not check_password(password,user["password"]):
        raise DomainError(401,"Invalid credentials")
    upgraded=password_hash(password) if user["password"].count(":")==1 else None
    with store.tx() as db:
        if upgraded:
            db.execute("UPDATE users SET password=? WHERE tenant_id=? AND id=? AND password=?",
                       (upgraded,user["tenant_id"],user["id"],user["password"]))
        audit(db,user["tenant_id"],"auth.login",actor=user["id"])
        return session(db,Principal(user["tenant_id"],user["id"],user["role"]))

def resolve(store:Store,token:str)->Principal:
    if not 20<=len(token)<=128: raise DomainError(401,"Invalid bearer token")
    digest=hashlib.sha256(token.encode()).hexdigest()
    with store.read() as db:
        user=db.execute("SELECT u.* FROM sessions s JOIN users u ON u.tenant_id=s.tenant_id AND u.id=s.user_id WHERE s.digest=? AND s.expires_at>?",(hashlib.sha256(token.encode()).hexdigest(),time.time())).fetchone()
        if user: return Principal(user["tenant_id"],user["id"],user["role"])
        key=db.execute("SELECT k.*,u.role FROM api_keys k JOIN users u ON u.tenant_id=k.tenant_id AND u.id=k.user_id WHERE k.digest=? AND k.revoked_at IS NULL AND k.expires_at>?",(digest,time.time())).fetchone()
    if not key: raise DomainError(401,"Invalid or expired bearer token")
    import json
    return Principal(key["tenant_id"],key["user_id"],key["role"],tuple(json.loads(key["scopes"])),True)

def create_api_key(store:Store,p:Principal,name:str,scopes:list[str],ttl_seconds:int)->dict:
    owner(p)
    allowed={"read","write"}
    if not name or len(name)>80 or not scopes or len(set(scopes))!=len(scopes) or not set(scopes)<=allowed: raise DomainError(422,"Invalid API key name or scopes")
    if not 60<=ttl_seconds<=7776000: raise DomainError(422,"API key expiry must be between 60 seconds and 90 days")
    token="ak_"+secrets.token_urlsafe(32); digest=hashlib.sha256(token.encode()).hexdigest(); key_id=id_(); now=time.time()
    import json
    with store.tx() as db:
        db.execute("INSERT INTO api_keys(id,digest,tenant_id,user_id,name,scopes,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?)",(key_id,digest,p.tenant_id,p.user_id,name,json.dumps(scopes),now,now+ttl_seconds))
        audit(db,p.tenant_id,"api_key.created",actor=p.user_id,name=name,scopes=scopes)
    return {"token":token,"key_id":key_id,"name":name,"scopes":scopes,"expires_at":now+ttl_seconds}

def revoke_api_key(store:Store,p:Principal,digest:str)->dict:
    owner(p)
    with store.tx() as db:
        changed=db.execute("UPDATE api_keys SET revoked_at=? WHERE id=? AND tenant_id=? AND revoked_at IS NULL",(time.time(),digest,p.tenant_id))
        if changed.rowcount: audit(db,p.tenant_id,"api_key.revoked",actor=p.user_id,key_digest=digest)
    return {"revoked":bool(changed.rowcount)}

def logout(store:Store,token:str,p:Principal)->dict:
    """Revoke exactly the authenticated session, never sibling sessions."""
    with store.tx() as db:
        deleted=db.execute("DELETE FROM sessions WHERE digest=? AND tenant_id=? AND user_id=?",
                           (hashlib.sha256(token.encode()).hexdigest(),p.tenant_id,p.user_id))
        if deleted.rowcount: audit(db,p.tenant_id,"auth.logout",actor=p.user_id)
    return {"revoked":True}

def owner(p:Principal)->None:
    if p.role!="owner": raise DomainError(403,"Owner permission required")

def add_member(store:Store,p:Principal,username:str,password:str)->dict:
    owner(p); u=id_(); pw=password_hash(password)
    try:
        with store.tx() as db:
            if getattr(store,"hosted",False) and db.execute("SELECT count(*) FROM users WHERE tenant_id=?",(p.tenant_id,)).fetchone()[0]>=20:
                raise DomainError(429,"Hosted demo member limit reached")
            db.execute("INSERT INTO users VALUES(?,?,?,?,?)",(p.tenant_id,u,username.casefold(),pw,"approver"))
            audit(db,p.tenant_id,"member.created",actor=p.user_id,member_id=u)
    except sqlite3.IntegrityError as exc:
        raise DomainError(409,"Username already exists") from exc
    return {"id":u,"username":username,"role":"approver"}


def key_permitted(method: str, path: str, scopes: tuple[str, ...]) -> bool:
    parts = path.strip("/").split("/")
    if parts[0] in {"members", "api-keys", "auth", "approvals"}:
        return method == "GET" and parts[0] == "approvals" and "read" in scopes
    if method == "GET":
        return "read" in scopes
    if parts[0] == "effectplane" or parts[-1] in {"decision","approve","reject"}:
        return False
    return "write" in scopes
