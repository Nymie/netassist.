#!/usr/bin/env python3
"""
SENAT-DSI-ASSIST — Gestion des interventions réseau
3 rôles : Directeur / Chef d'équipe / Technicien
Aucune dépendance externe — Python 3.6+ uniquement
Lancer : python3 app.py  →  http://localhost:8080
"""

import sqlite3, re, hashlib
from datetime import datetime, date
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse, unquote_plus
from pathlib import Path

DB_PATH = Path(__file__).parent / "senat_dsi_assist.db"
SECRET  = "senat-dsi-assist-secret-2026"

# ══════════════════════════════════════════════════════════════
#  BASE DE DONNÉES
# ══════════════════════════════════════════════════════════════

def get_db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn

def init_db():
    with get_db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            nom       TEXT NOT NULL,
            email     TEXT UNIQUE NOT NULL,
            password  TEXT NOT NULL,
            role      TEXT NOT NULL DEFAULT 'technicien',
            actif     INTEGER NOT NULL DEFAULT 1,
            created   TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS interventions (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            date_inter   TEXT NOT NULL,
            heure_debut  TEXT,
            heure_fin    TEXT,
            direction    TEXT NOT NULL,
            utilisateur  TEXT NOT NULL,
            poste        TEXT,
            type_inter   TEXT NOT NULL,
            taches       TEXT NOT NULL,
            statut       TEXT NOT NULL DEFAULT 'Résolu',
            observations TEXT,
            technicien_id INTEGER NOT NULL,
            created      TEXT DEFAULT (datetime('now')),
            FOREIGN KEY(technicien_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS taches_assignees (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            titre        TEXT NOT NULL,
            description  TEXT,
            priorite     TEXT NOT NULL DEFAULT 'normale',
            deadline     TEXT,
            statut       TEXT NOT NULL DEFAULT 'assignée',
            assigne_par  INTEGER NOT NULL,
            assigne_a    INTEGER NOT NULL,
            commentaire  TEXT,
            created      TEXT DEFAULT (datetime('now')),
            updated      TEXT DEFAULT (datetime('now')),
            FOREIGN KEY(assigne_par) REFERENCES users(id),
            FOREIGN KEY(assigne_a)   REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS notifications (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id  INTEGER NOT NULL,
            message  TEXT NOT NULL,
            lien     TEXT DEFAULT '',
            lu       INTEGER DEFAULT 0,
            created  TEXT DEFAULT (datetime('now')),
            FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS parametres (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            categorie  TEXT NOT NULL,
            valeur     TEXT NOT NULL,
            ordre      INTEGER DEFAULT 0,
            UNIQUE(categorie, valeur)
        );
        """)
        # Insérer les valeurs par défaut si la table est vide
        if not c.execute("SELECT 1 FROM parametres").fetchone():
            defauts = [
                ("direction","Direction Générale",1),
                ("direction","Direction Financière",2),
                ("direction","Direction Ressources Humaines",3),
                ("direction","Direction Commerciale",4),
                ("direction","Direction Technique",5),
                ("direction","Direction Informatique",6),
                ("direction","Direction Juridique",7),
                ("direction","Direction Marketing",8),
                ("direction","Direction Logistique",9),
                ("direction","Direction de la Production",10),
                ("direction","Autre",99),
                ("type_inter","Panne matérielle",1),
                ("type_inter","Connexion réseau",2),
                ("type_inter","Configuration IP/VLAN",3),
                ("type_inter","Problème WiFi",4),
                ("type_inter","Imprimante",5),
                ("type_inter","Logiciel",6),
                ("type_inter","VPN",7),
                ("type_inter","Téléphonie IP",8),
                ("type_inter","Sécurité / Accès",9),
                ("type_inter","Installation équipement",10),
                ("type_inter","Câblage",11),
                ("type_inter","Autre",99),
                ("statut_inter","Résolu",1),
                ("statut_inter","En cours",2),
                ("statut_inter","En attente pièces",3),
                ("statut_inter","Escaladé",4),
                ("statut_inter","Non résolu",5),
            ]
            c.executemany("INSERT OR IGNORE INTO parametres(categorie,valeur,ordre) VALUES(?,?,?)", defauts)
        # Aucun compte démo — le Directeur crée lui-même les accès via /equipe

# ══════════════════════════════════════════════════════════════
#  AUTH HELPERS
# ══════════════════════════════════════════════════════════════

def hash_pw(pw):
    return hashlib.sha256((pw + SECRET).encode()).hexdigest()

def make_session(uid):
    sig = hashlib.sha256((str(uid) + SECRET).encode()).hexdigest()[:16]
    return f"session={uid}.{sig}; Path=/; HttpOnly; SameSite=Lax"

def check_session(cookie):
    if not cookie: return None
    for part in cookie.split(';'):
        part = part.strip()
        if part.startswith("session="):
            val = part[8:]
            try:
                uid_str, sig = val.rsplit(".", 1)
                expected = hashlib.sha256((uid_str + SECRET).encode()).hexdigest()[:16]
                if sig == expected:
                    return int(uid_str)
            except: pass
    return None

def get_user(uid):
    with get_db() as c:
        return c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

def notifier(user_id, message, lien=""):
    with get_db() as c:
        c.execute("INSERT INTO notifications(user_id,message,lien) VALUES(?,?,?)",
                  (user_id, message, lien))

def count_notifs(uid):
    with get_db() as c:
        return c.execute("SELECT COUNT(*) FROM notifications WHERE user_id=? AND lu=0", (uid,)).fetchone()[0]

# ══════════════════════════════════════════════════════════════
#  CONSTANTES (fixes — non modifiables)
# ══════════════════════════════════════════════════════════════

STATUTS_TACHE = ["assignée","en cours","terminée","bloquée"]
PRIORITES     = ["basse","normale","haute","urgente"]
ROLE_LABELS   = {"directeur": "Directeur", "chef": "Chef d'équipe", "technicien": "Technicien"}
ROLE_COLORS   = {"directeur": "#F59E0B", "chef": "#A78BFA", "technicien": "#22C55E"}

# ── Getters dynamiques (depuis la DB) ──────────────────────────

def get_param(categorie):
    with get_db() as c:
        rows = c.execute("SELECT valeur FROM parametres WHERE categorie=? ORDER BY ordre,valeur", (categorie,)).fetchall()
    return [r["valeur"] for r in rows]

def get_directions():   return get_param("direction")
def get_types_inter():  return get_param("type_inter")
def get_statuts_inter():return get_param("statut_inter")

# ══════════════════════════════════════════════════════════════
#  CSS / BASE HTML
# ══════════════════════════════════════════════════════════════

CSS = """
:root{
  --acc:#3B82F6;--acc2:#2563EB;--acc-glow:rgba(59,130,246,.15);
  --green:#22C55E;--amber:#F59E0B;--red:#EF4444;--purple:#A78BFA;
  --font:'IBM Plex Sans',system-ui,sans-serif;
  --mono:'IBM Plex Mono',monospace;
  --r:6px;--r-lg:10px;--r-xl:14px;
}
/* === MODE SOMBRE (défaut) === */
[data-theme="dark"]{
  --bg:#0C0E14;--surf:#13161F;--surf2:#191D28;--surf3:#1F2433;
  --border:#252A38;--border2:#2E3547;
  --text:#EDF0F7;--muted:#7D8CA3;--hint:#3D4A5C;
}
/* === MODE CLAIR === */
[data-theme="light"]{
  --bg:#F1F3F7;--surf:#FFFFFF;--surf2:#F7F8FA;--surf3:#ECEEF2;
  --border:#DDE0E8;--border2:#C8CDD8;
  --text:#111827;--muted:#4B5563;--hint:#9CA3AF;
}
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:var(--font);background:var(--bg);color:var(--text);font-size:14px;line-height:1.6;min-height:100vh}
a{color:inherit;text-decoration:none}
input,select,textarea,button{font-family:inherit;font-size:14px}

/* Layout */
.layout{display:grid;grid-template-columns:230px 1fr;grid-template-rows:52px 1fr;min-height:100vh}
.topbar{grid-column:1/-1;background:var(--surf);border-bottom:1px solid var(--border);
  display:flex;align-items:center;gap:14px;padding:0 22px;position:sticky;top:0;z-index:100}
.logo{display:flex;align-items:center;gap:9px;font-weight:700;font-size:15.5px;letter-spacing:-.3px;color:var(--text)}
.logo-dot{width:8px;height:8px;border-radius:50%;background:var(--acc);box-shadow:0 0 8px var(--acc)}
.topbar-right{margin-left:auto;display:flex;align-items:center;gap:12px}
.notif-btn{position:relative;width:34px;height:34px;border-radius:var(--r);border:1px solid var(--border2);
  background:var(--surf2);display:flex;align-items:center;justify-content:center;cursor:pointer;
  color:var(--muted);transition:all .15s}
.notif-btn:hover{border-color:var(--acc);color:var(--acc)}
.notif-dot{position:absolute;top:5px;right:5px;width:7px;height:7px;border-radius:50%;
  background:var(--red);border:1.5px solid var(--surf)}
.topbar-user{display:flex;align-items:center;gap:9px;padding:5px 10px;border-radius:var(--r);
  border:1px solid var(--border2);background:var(--surf2)}
.user-name-top{font-size:13px;font-weight:500}
.user-role-top{font-size:11px;padding:1px 7px;border-radius:20px;font-weight:600}
.logout-a{color:var(--hint);font-size:12px;transition:color .15s;padding:2px 4px}
.logout-a:hover{color:var(--red)}

/* Sidebar */
.sidebar{background:var(--surf);border-right:1px solid var(--border);padding:14px 10px;
  display:flex;flex-direction:column;gap:2px;overflow-y:auto}
.nav-section{font-size:10.5px;font-weight:700;color:var(--hint);letter-spacing:.8px;
  text-transform:uppercase;padding:10px 10px 5px;margin-top:4px}
.nav-item{display:flex;align-items:center;gap:10px;padding:9px 11px;border-radius:var(--r);
  color:var(--muted);font-size:13.5px;font-weight:500;transition:all .15s;cursor:pointer}
.nav-item svg{width:17px;height:17px;flex-shrink:0}
.nav-item:hover{background:var(--surf2);color:var(--text)}
.nav-item.active{background:var(--acc-glow);color:var(--acc);border:1px solid rgba(59,130,246,.25)}
.nav-item .nav-badge{margin-left:auto;background:var(--red);color:#fff;font-size:10px;
  font-weight:700;padding:1px 6px;border-radius:20px}
.sidebar-sep{border:none;border-top:1px solid var(--border);margin:8px 0}

/* Main */
.main{padding:26px 30px;overflow-x:hidden;background:var(--bg)}
.page-hdr{display:flex;align-items:center;gap:10px;margin-bottom:22px}
.page-title{font-size:19px;font-weight:700;letter-spacing:-.4px}
.page-sub{font-size:13px;color:var(--muted);margin-top:1px}
.page-actions{margin-left:auto;display:flex;gap:8px}

/* Cards */
.card{background:var(--surf);border:1px solid var(--border);border-radius:var(--r-lg);padding:20px 22px;margin-bottom:16px}
.card-title{font-size:11.5px;font-weight:700;color:var(--hint);text-transform:uppercase;
  letter-spacing:.7px;margin-bottom:14px;display:flex;align-items:center;gap:8px}

/* Stats */
.stats-row{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:20px}
.stat{background:var(--surf);border:1px solid var(--border);border-radius:var(--r-lg);
  padding:16px 18px;position:relative;overflow:hidden}
.stat::before{content:'';position:absolute;bottom:0;left:0;right:0;height:2px}
.stat.blue::before{background:var(--acc)}
.stat.green::before{background:var(--green)}
.stat.amber::before{background:var(--amber)}
.stat.red::before{background:var(--red)}
.stat-val{font-size:30px;font-weight:700;font-family:var(--mono);letter-spacing:-1.5px}
.stat-val.blue{color:var(--acc)}
.stat-val.green{color:var(--green)}
.stat-val.amber{color:var(--amber)}
.stat-val.red{color:var(--red)}
.stat-lbl{font-size:12px;color:var(--hint);margin-top:3px}

/* Buttons */
.btn{display:inline-flex;align-items:center;gap:7px;padding:8px 15px;border-radius:var(--r);
  border:1px solid var(--border2);background:var(--surf2);color:var(--text);font-size:13.5px;
  font-weight:500;cursor:pointer;transition:all .15s;white-space:nowrap}
.btn:hover{border-color:var(--muted);background:var(--surf3)}
.btn:active{transform:scale(.98)}
.btn-primary{background:var(--acc);color:#fff;border-color:var(--acc);font-weight:600}
.btn-primary:hover{background:var(--acc2);border-color:var(--acc2)}
.btn-success{background:rgba(34,197,94,.15);color:var(--green);border-color:rgba(34,197,94,.2)}
.btn-success:hover{background:rgba(34,197,94,.25)}
.btn-danger{background:rgba(239,68,68,.12);color:var(--red);border-color:rgba(239,68,68,.2)}
.btn-danger:hover{background:rgba(239,68,68,.22)}
.btn-sm{padding:5px 11px;font-size:12.5px}
.btn-xs{padding:3px 8px;font-size:11.5px}

/* Forms */
.form-grid{display:grid;grid-template-columns:1fr 1fr;gap:14px}
.form-grid.g3{grid-template-columns:1fr 1fr 1fr}
.form-group{display:flex;flex-direction:column;gap:5px}
.form-group.full{grid-column:1/-1}
label{font-size:11.5px;font-weight:600;color:var(--muted);letter-spacing:.3px;text-transform:uppercase}
input,select,textarea{background:var(--surf2);border:1px solid var(--border2);border-radius:var(--r);
  padding:9px 12px;color:var(--text);transition:border-color .15s;width:100%}
input:focus,select:focus,textarea:focus{outline:none;border-color:var(--acc);
  box-shadow:0 0 0 3px var(--acc-glow)}
textarea{resize:vertical;min-height:90px;font-family:var(--font)}
select option{background:var(--surf2)}

/* Table */
.tbl-wrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:13.5px}
th{font-size:11px;font-weight:700;color:var(--hint);text-align:left;padding:9px 13px;
  border-bottom:1px solid var(--border);background:var(--surf);text-transform:uppercase;letter-spacing:.5px;white-space:nowrap}
td{padding:11px 13px;border-bottom:1px solid var(--border);vertical-align:middle}
tr:last-child td{border-bottom:none}
tr:hover td{background:rgba(255,255,255,.015)}
.tr-link{cursor:pointer}

/* Badges */
.badge{font-size:11px;font-weight:600;padding:2px 9px;border-radius:20px;white-space:nowrap;display:inline-block}
.b-green{background:rgba(34,197,94,.15);color:#4ADE80}
.b-amber{background:rgba(245,158,11,.15);color:#FCD34D}
.b-red{background:rgba(239,68,68,.15);color:#FCA5A5}
.b-blue{background:rgba(59,130,246,.15);color:#93C5FD}
.b-purple{background:rgba(167,139,250,.15);color:#C4B5FD}
.b-gray{background:rgba(255,255,255,.08);color:var(--muted)}

/* Priority */
.prio-urgente{background:rgba(239,68,68,.15);color:#FCA5A5}
.prio-haute{background:rgba(245,158,11,.15);color:#FCD34D}
.prio-normale{background:rgba(59,130,246,.15);color:#93C5FD}
.prio-basse{background:rgba(255,255,255,.06);color:var(--muted)}

/* Role badge */
.role-badge{font-size:11px;font-weight:600;padding:2px 8px;border-radius:20px}

/* Tache card */
.tache-card{background:var(--surf2);border:1px solid var(--border2);border-radius:var(--r-lg);
  padding:14px 16px;margin-bottom:10px;transition:border-color .2s}
.tache-card:hover{border-color:var(--border)}
.tache-card.urgente{border-left:3px solid var(--red)}
.tache-card.haute{border-left:3px solid var(--amber)}
.tache-card.normale{border-left:3px solid var(--acc)}
.tache-card.basse{border-left:3px solid var(--hint)}
.tache-titre{font-size:14px;font-weight:600;margin-bottom:6px}
.tache-desc{font-size:13px;color:var(--muted);margin-bottom:10px;line-height:1.6}
.tache-meta{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.tache-deadline{font-size:12px;color:var(--hint);display:flex;align-items:center;gap:4px}
.tache-deadline.late{color:var(--red)}
.assigne-chip{display:flex;align-items:center;gap:6px;font-size:12.5px;color:var(--muted)}

/* Avatar */
.av{border-radius:50%;background:var(--acc-glow);color:var(--acc);font-size:11px;
  font-weight:700;display:flex;align-items:center;justify-content:center;
  border:1px solid rgba(59,130,246,.25);flex-shrink:0}
.av-sm{width:28px;height:28px}
.av-md{width:36px;height:36px;font-size:13px}
.av-lg{width:46px;height:46px;font-size:15px}

/* Alert */
.alert{padding:10px 14px;border-radius:var(--r);margin-bottom:14px;font-size:13.5px;
  font-weight:500;border:1px solid}
.alert-ok{background:rgba(34,197,94,.08);color:#4ADE80;border-color:rgba(34,197,94,.25)}
.alert-err{background:rgba(239,68,68,.08);color:#FCA5A5;border-color:rgba(239,68,68,.25)}
.alert-info{background:var(--acc-glow);color:#93C5FD;border-color:rgba(59,130,246,.25)}

/* Detail */
.detail-grid{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.drow{background:var(--surf2);border-radius:var(--r);padding:10px 13px}
.drow.full{grid-column:1/-1}
.d-lbl{font-size:10.5px;font-weight:700;color:var(--hint);text-transform:uppercase;
  letter-spacing:.5px;margin-bottom:3px}
.d-val{font-size:13.5px;color:var(--text)}

/* Theme toggle */
.theme-btn{width:34px;height:34px;border-radius:var(--r);border:1px solid var(--border2);
  background:var(--surf2);display:flex;align-items:center;justify-content:center;
  cursor:pointer;color:var(--muted);transition:all .15s;font-size:16px;line-height:1}
.theme-btn:hover{border-color:var(--acc);color:var(--acc)}

/* Auth */
.auth-wrap{min-height:100vh;display:flex;align-items:center;justify-content:center;
  background:var(--bg);padding:24px}
.auth-card{background:var(--surf);border:1px solid var(--border);border-radius:var(--r-xl);
  padding:36px 42px;width:100%;max-width:400px}
.auth-logo{font-size:21px;font-weight:800;margin-bottom:4px;letter-spacing:-.4px}
.auth-sub{color:var(--muted);font-size:13px;margin-bottom:26px}
.auth-foot{margin-top:16px;text-align:center;font-size:13px;color:var(--hint)}
.auth-foot a{color:var(--acc)}

/* Light mode overrides */
[data-theme="light"] tr:hover td{background:rgba(0,0,0,.025)}
[data-theme="light"] .nav-item.active{background:rgba(59,130,246,.1)}
[data-theme="light"] select option{background:#fff;color:#111}

/* Notif */
.notif-list{display:flex;flex-direction:column}
.notif-item{display:flex;gap:12px;padding:14px 16px;border-bottom:1px solid var(--border)}
.notif-item:last-child{border-bottom:none}
.notif-item.unread{background:rgba(59,130,246,.05)}
.notif-nd{width:8px;height:8px;border-radius:50%;background:var(--acc);flex-shrink:0;margin-top:6px}
.notif-nd.read{background:transparent;border:1px solid var(--hint)}
.notif-msg{font-size:13.5px;flex:1}
.notif-time{font-size:11px;color:var(--hint);margin-top:3px}

/* Misc */
.mono{font-family:var(--mono)}
.tag{display:inline-block;font-size:11px;background:rgba(59,130,246,.1);color:var(--acc);
  border:1px solid rgba(59,130,246,.2);padding:1px 7px;border-radius:20px;font-family:var(--mono)}
.empty{text-align:center;padding:44px 20px;color:var(--hint);font-size:13.5px}
.sep{border:none;border-top:1px solid var(--border);margin:14px 0}
.search-row{display:flex;gap:8px;margin-bottom:16px;flex-wrap:wrap;align-items:center}
.search-row input{flex:1;min-width:180px}
.search-row select{min-width:160px}
"""

def base(title, content, user=None, active="", notif_count=0):
    if not user:
        return f"""<!DOCTYPE html><html lang="fr" data-theme="dark" id="root"><head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} — SENAT-DSI-ASSIST</title>
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500&display=swap" rel="stylesheet">
<style>{CSS}</style></head><body>{content}
<script>
var t=localStorage.getItem('na_theme')||'dark';
document.getElementById('root').setAttribute('data-theme',t);
</script>
</body></html>"""

    role = user["role"]
    role_label = ROLE_LABELS.get(role, role)
    role_color = ROLE_COLORS.get(role, "#888")
    initials = "".join(p[0].upper() for p in str(user["nom"]).split()[:2])

    # Navigation selon rôle
    def _a(href, key, icon_path, label, is_circle=False):
        cls = "active" if active == key else ""
        if is_circle:
            svg = f'<svg fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="16"/><line x1="8" y1="12" x2="16" y2="12"/></svg>'
        else:
            svg = f'<svg fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24"><path d="{icon_path}"/></svg>'
        return f'<a href="{href}" class="nav-item {cls}">{svg}{label}</a>'

    nav = ""
    nav += _a("/", "dash", "M3 12l2-2m0 0l7-7 7 7M5 10v10a1 1 0 001 1h3m10-11l2 2m-2-2v10a1 1 0 01-1 1h-3m-6 0a1 1 0 001-1v-4a1 1 0 011-1h2a1 1 0 011 1v4a1 1 0 001 1m-6 0h6", "Tableau de bord")

    if role in ("directeur", "chef"):
        nav += '<div class="nav-section">Assignation</div>'
        nav += _a("/assigner", "assigner", "M12 4v16m8-8H4", "Assigner une tâche")
        nav += _a("/taches_equipe", "taches_eq", "M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2m-3 7h3m-3 4h3m-6-4h.01M9 16h.01", "Tâches de l'équipe")

    nav += '<div class="nav-section">Interventions</div>'
    nav += _a("/new", "new", "", "Nouvelle intervention", is_circle=True)
    nav += _a("/history", "hist", "M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2", "Historique")
    nav += _a("/stats", "stats", "M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m-6 0a2 2 0 002 2h2a2 2 0 002-2m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2z", "Statistiques")

    if role == "directeur":
        nav += '<div class="nav-section">Administration</div>'
        equipe_cls = "active" if active == "equipe" else ""
        param_cls  = "active" if active == "params" else ""
        nav += ('<a href="/equipe" class="nav-item ' + equipe_cls + '">' +
                '<svg fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">' +
                '<path d="M17 21v-2a4 4 0 00-4-4H5a4 4 0 00-4 4v2"/>' +
                '<circle cx="9" cy="7" r="4"/>' +
                '<path d="M23 21v-2a4 4 0 00-3-3.87M16 3.13a4 4 0 010 7.75"/>' +
                '</svg>Gérer l\'équipe</a>')
        nav += ('<a href="/parametres" class="nav-item ' + param_cls + '">' +
                '<svg fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">' +
                '<path d="M12 15a3 3 0 100-6 3 3 0 000 6z"/>' +
                '<path d="M19.4 15a1.65 1.65 0 00.33 1.82l.06.06a2 2 0 010 2.83 2 2 0 01-2.83 0l-.06-.06a1.65 1.65 0 00-1.82-.33 1.65 1.65 0 00-1 1.51V21a2 2 0 01-2 2 2 2 0 01-2-2v-.09A1.65 1.65 0 009 19.4a1.65 1.65 0 00-1.82.33l-.06.06a2 2 0 01-2.83 0 2 2 0 010-2.83l.06-.06A1.65 1.65 0 004.68 15a1.65 1.65 0 00-1.51-1H3a2 2 0 01-2-2 2 2 0 012-2h.09A1.65 1.65 0 004.6 9a1.65 1.65 0 00-.33-1.82l-.06-.06a2 2 0 010-2.83 2 2 0 012.83 0l.06.06A1.65 1.65 0 009 4.68a1.65 1.65 0 001-1.51V3a2 2 0 012-2 2 2 0 012 2v.09a1.65 1.65 0 001 1.51 1.65 1.65 0 001.82-.33l.06-.06a2 2 0 012.83 0 2 2 0 010 2.83l-.06.06A1.65 1.65 0 0019.4 9a1.65 1.65 0 001.51 1H21a2 2 0 012 2 2 2 0 01-2 2h-.09a1.65 1.65 0 00-1.51 1z"/>' +
                '</svg>Paramètres</a>')

    nd_html = '<div class="notif-dot"></div>' if notif_count > 0 else ""
    notif_badge = '<span class="nav-badge">' + str(notif_count) + '</span>' if notif_count > 0 else ""
    notif_cls = "active" if active == "notifs" else ""
    nav += '<div class="sidebar-sep"></div>'
    nav += ('<a href="/notifications" class="nav-item ' + notif_cls + '">' +
            '<svg fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">' +
            '<path d="M18 8A6 6 0 006 8c0 7-3 9-3 9h18s-3-2-3-9"/>' +
            '<path d="M13.73 21a2 2 0 01-3.46 0"/></svg>Notifications' + notif_badge + '</a>')

    return f"""<!DOCTYPE html><html lang="fr" data-theme="dark" id="root"><head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} — SENAT-DSI-ASSIST</title>
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500&display=swap" rel="stylesheet">
<style>{CSS}</style></head><body>
<div class="layout">
  <div class="topbar">
    <div class="logo"><div class="logo-dot"></div>SENAT-<span style="color:var(--acc)">DSI-ASSIST</span></div>
    <div class="topbar-right">
      <button class="theme-btn" onclick="toggleTheme()" id="theme-icon" title="Changer le thème">🌙</button>
      <a href="/notifications" class="notif-btn">{nd_html}
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" width="17" height="17"><path d="M18 8A6 6 0 006 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 01-3.46 0"/></svg>
      </a>
      <div class="topbar-user">
        <div class="av av-sm">{initials}</div>
        <div>
          <div class="user-name-top">{user['nom']}</div>
        </div>
        <span class="user-role-top" style="background:rgba(255,255,255,.07);color:{role_color}">{role_label}</span>
        <a href="/logout" class="logout-a" title="Déconnexion">✕</a>
      </div>
    </div>
  </div>
  <nav class="sidebar">{nav}</nav>
  <main class="main">{content}</main>
</div>
<script>
function toggleTheme(){{
  var r=document.getElementById('root');
  var cur=r.getAttribute('data-theme');
  var next=cur==='dark'?'light':'dark';
  r.setAttribute('data-theme',next);
  localStorage.setItem('na_theme',next);
  document.getElementById('theme-icon').textContent=next==='dark'?'🌙':'☀️';
}}
(function(){{
  var t=localStorage.getItem('na_theme')||'dark';
  document.getElementById('root').setAttribute('data-theme',t);
  var btn=document.getElementById('theme-icon');
  if(btn) btn.textContent=t==='dark'?'🌙':'☀️';
}})();
</script>
</body></html>"""

# ══════════════════════════════════════════════════════════════
#  PAGES
# ══════════════════════════════════════════════════════════════

def g(data, key): return unquote_plus(data.get(key, [""])[0].strip())

def sel_options(items, selected="", empty_label=None):
    html = f'<option value="">{empty_label}</option>' if empty_label else ""
    for item in items:
        val = item if isinstance(item, str) else item[0]
        lbl = item if isinstance(item, str) else item[1]
        html += f'<option value="{val}" {"selected" if val==selected else ""}>{lbl}</option>'
    return html

def badge_statut_tache(s):
    m = {"assignée":"b-blue","en cours":"b-amber","terminée":"b-green","bloquée":"b-red"}
    return f'<span class="badge {m.get(s,"b-gray")}">{s}</span>'

def badge_prio(p):
    return f'<span class="badge prio-{p}">{p}</span>'

def is_late(deadline_str):
    try: return datetime.strptime(deadline_str, "%Y-%m-%d").date() < date.today()
    except: return False

# ── Setup initial (premier lancement) ─────────────────────────

def page_setup(err=""):
    a = f'<div class="alert alert-err">{err}</div>' if err else ""
    return f"""<div class="auth-wrap"><div class="auth-card">
    <div class="auth-logo">SENAT-<span style="color:var(--acc)">DSI-ASSIST</span></div>
    <div class="auth-sub">Direction des Systèmes d'Information</div>
    <div style="margin-bottom:20px;padding:12px 14px;background:rgba(59,130,246,.08);
      border:1px solid rgba(59,130,246,.25);border-radius:var(--r);font-size:13px;color:#93C5FD">
      🛠️ <strong>Configuration initiale</strong><br>
      Créez le compte <strong>Directeur</strong> de la plateforme.<br>
      Ce compte aura tous les droits d'administration.
    </div>
    {a}
    <form method="POST" action="/setup">
      <div class="form-group" style="margin-bottom:12px"><label>Nom complet du Directeur</label>
        <input type="text" name="nom" placeholder="Ex : Kouadio Jean-Baptiste" required autofocus></div>
      <div class="form-group" style="margin-bottom:12px"><label>Email</label>
        <input type="email" name="email" placeholder="directeur@senat.ci" required></div>
      <div class="form-group" style="margin-bottom:6px"><label>Mot de passe</label>
        <input type="password" name="password" id="pw1" minlength="6" required
          oninput="checkPw()"></div>
      <div class="form-group" style="margin-bottom:18px"><label>Confirmer le mot de passe</label>
        <input type="password" name="password2" id="pw2" minlength="6" required
          oninput="checkPw()"></div>
      <div id="pw-msg" style="font-size:12px;margin-bottom:12px;display:none"></div>
      <button type="submit" id="submit-btn" class="btn btn-primary"
        style="width:100%;justify-content:center;padding:10px">
        ✓ Créer le compte Directeur
      </button>
    </form>
    <script>
    function checkPw(){{
      var p1=document.getElementById('pw1').value;
      var p2=document.getElementById('pw2').value;
      var msg=document.getElementById('pw-msg');
      var btn=document.getElementById('submit-btn');
      if(p2.length===0){{msg.style.display='none';return;}}
      if(p1===p2){{
        msg.style.display='block';msg.style.color='#4ADE80';
        msg.textContent='✓ Les mots de passe correspondent';
        btn.disabled=false;
      }}else{{
        msg.style.display='block';msg.style.color='#FCA5A5';
        msg.textContent='✗ Les mots de passe ne correspondent pas';
        btn.disabled=true;
      }}
    }}
    </script>
    </div></div>"""

# ── Login ──────────────────────────────────────────────────────

def page_login(err=""):
    a = f'<div class="alert alert-err">{err}</div>' if err else ""
    return f"""<div class="auth-wrap"><div class="auth-card">
    <div class="auth-logo">SENAT-<span style="color:var(--acc)">DSI-ASSIST</span></div>
    <div class="auth-sub">Direction des Systèmes d'Information — Gestion des interventions</div>
    {a}
    <form method="POST" action="/login">
      <div class="form-group" style="margin-bottom:12px"><label>Email</label>
        <input type="email" name="email" placeholder="votre@email.com" required autofocus></div>
      <div class="form-group" style="margin-bottom:18px"><label>Mot de passe</label>
        <input type="password" name="password" required></div>
      <button type="submit" class="btn btn-primary" style="width:100%;justify-content:center;padding:10px">
        Se connecter</button>
    </form>
    </div></div>"""

def page_register(err=""):
    a = f'<div class="alert alert-err">{err}</div>' if err else ""
    return f"""<div class="auth-wrap"><div class="auth-card">
    <div class="auth-logo">SENAT-<span style="color:var(--acc)">DSI-ASSIST</span></div>
    <div class="auth-sub">Créer un compte technicien</div>
    {a}
    <form method="POST" action="/register">
      <div class="form-group" style="margin-bottom:12px"><label>Nom complet</label>
        <input type="text" name="nom" placeholder="Prénom Nom" required></div>
      <div class="form-group" style="margin-bottom:12px"><label>Email</label>
        <input type="email" name="email" required></div>
      <div class="form-group" style="margin-bottom:18px"><label>Mot de passe</label>
        <input type="password" name="password" minlength="6" required></div>
      <button type="submit" class="btn btn-primary" style="width:100%;justify-content:center;padding:10px">
        Créer le compte</button>
    </form>
    <div class="auth-foot"><a href="/login">← Retour connexion</a></div>
    <div style="margin-top:14px;padding:10px 12px;background:var(--surf2);border-radius:var(--r);border:1px solid var(--border2);font-size:12px;color:var(--hint)">
      ℹ️ Les rôles Chef d'équipe et Directeur sont attribués par le Directeur depuis l'espace Administration.
    </div>
    </div></div>"""

# ── Dashboard ──────────────────────────────────────────────────

def page_dashboard(uid, user, nc):
    role = user["role"]
    with get_db() as c:
        total_inter = c.execute("SELECT COUNT(*) FROM interventions").fetchone()[0]
        today_inter = c.execute("SELECT COUNT(*) FROM interventions WHERE date_inter=?",
                                (date.today().isoformat(),)).fetchone()[0]

        if role == "technicien":
            # Tâches assignées à ce technicien
            mes_taches = c.execute("""SELECT t.*,u.nom as par_nom FROM taches_assignees t
                JOIN users u ON u.id=t.assigne_par
                WHERE t.assigne_a=? ORDER BY
                CASE t.priorite WHEN 'urgente' THEN 1 WHEN 'haute' THEN 2
                WHEN 'normale' THEN 3 ELSE 4 END, t.created DESC""", (uid,)).fetchall()
            nb_en_cours = sum(1 for t in mes_taches if t["statut"]=="en cours")
            nb_assignee = sum(1 for t in mes_taches if t["statut"]=="assignée")
            nb_done     = sum(1 for t in mes_taches if t["statut"]=="terminée")
            mes_inter   = c.execute("SELECT COUNT(*) FROM interventions WHERE technicien_id=?", (uid,)).fetchone()[0]

            taches_html = ""
            for t in mes_taches:
                if t["statut"] == "terminée": continue  # masquer les terminées du dashboard
                late = t["deadline"] and is_late(t["deadline"])
                dl_cls = "late" if late else ""
                dl_txt = f'📅 {t["deadline"]}{"  ⚠ En retard" if late else ""}' if t["deadline"] else "Pas de deadline"
                taches_html += f"""<div class="tache-card {t['priorite']}">
                  <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:10px">
                    <div class="tache-titre">{t['titre']}</div>
                    {badge_prio(t['priorite'])}
                  </div>
                  {f'<div class="tache-desc">{t["description"]}</div>' if t["description"] else ""}
                  <div class="tache-meta">
                    {badge_statut_tache(t['statut'])}
                    <span class="tache-deadline {dl_cls}">{dl_txt}</span>
                    <span style="font-size:12px;color:var(--hint);margin-left:auto">
                      Assigné par : <strong style="color:var(--muted)">{t['par_nom']}</strong>
                    </span>
                  </div>
                  <div style="margin-top:12px;display:flex;gap:8px;flex-wrap:wrap">
                    {'<form method="POST" action="/tache/'+str(t['id'])+'/statut" style="display:inline"><input type="hidden" name="statut" value="en cours"><button class="btn btn-xs btn-primary">▶ Démarrer</button></form>' if t['statut']=='assignée' else ''}
                    {'<form method="POST" action="/tache/'+str(t['id'])+'/statut" style="display:inline"><input type="hidden" name="statut" value="terminée"><button class="btn btn-xs btn-success">✓ Marquer terminée</button></form>' if t['statut']=='en cours' else ''}
                    {'<form method="POST" action="/tache/'+str(t['id'])+'/statut" style="display:inline"><input type="hidden" name="statut" value="bloquée"><button class="btn btn-xs btn-danger">⚠ Bloquer</button></form>' if t['statut']=='en cours' else ''}
                    <a href="/tache/{t['id']}" class="btn btn-xs">Détails</a>
                  </div>
                </div>"""
            if not taches_html:
                taches_html = '<div class="empty">✅ Aucune tâche en attente — Tout est à jour !</div>'

            return f"""
            <div class="page-hdr">
              <div>
                <div class="page-title">Bonjour, {user['nom'].split()[0]} 👋</div>
                <div class="page-sub">Voici vos tâches assignées et votre activité</div>
              </div>
              <div class="page-actions">
                <a href="/new" class="btn btn-primary">+ Nouvelle intervention</a>
              </div>
            </div>
            <div class="stats-row">
              <div class="stat blue"><div class="stat-val blue">{nb_assignee}</div><div class="stat-lbl">Tâches assignées</div></div>
              <div class="stat amber"><div class="stat-val amber">{nb_en_cours}</div><div class="stat-lbl">En cours</div></div>
              <div class="stat green"><div class="stat-val green">{nb_done}</div><div class="stat-lbl">Terminées</div></div>
              <div class="stat"><div class="stat-val">{mes_inter}</div><div class="stat-lbl">Mes interventions</div></div>
            </div>
            <div class="card">
              <div class="card-title">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" width="15" height="15"><path d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2"/></svg>
                Mes tâches assignées
              </div>
              {taches_html}
            </div>"""

        else:
            # Vue Directeur / Chef
            all_taches = c.execute("""SELECT t.*,u.nom as tech_nom,p.nom as par_nom
                FROM taches_assignees t
                JOIN users u ON u.id=t.assigne_a
                JOIN users p ON p.id=t.assigne_par
                ORDER BY CASE t.priorite WHEN 'urgente' THEN 1 WHEN 'haute' THEN 2
                WHEN 'normale' THEN 3 ELSE 4 END, t.created DESC LIMIT 6""").fetchall()
            nb_assignees = c.execute("SELECT COUNT(*) FROM taches_assignees WHERE statut='assignée'").fetchone()[0]
            nb_cours = c.execute("SELECT COUNT(*) FROM taches_assignees WHERE statut='en cours'").fetchone()[0]
            nb_done_t = c.execute("SELECT COUNT(*) FROM taches_assignees WHERE statut='terminée'").fetchone()[0]
            nb_agents = c.execute("SELECT COUNT(*) FROM users WHERE role='technicien' AND actif=1").fetchone()[0]

            rows = ""
            for t in all_taches:
                late = t["deadline"] and is_late(t["deadline"]) and t["statut"] != "terminée"
                rows += f"""<tr>
                  <td style="font-weight:600">{t['titre']}</td>
                  <td><div class="assigne-chip">
                    <div class="av av-sm">{"".join(p[0].upper() for p in t['tech_nom'].split()[:2])}</div>
                    {t['tech_nom']}</div></td>
                  <td>{badge_prio(t['priorite'])}</td>
                  <td>{badge_statut_tache(t['statut'])}</td>
                  <td style="font-size:12px;{'color:var(--red)' if late else 'color:var(--muted)'}">{t['deadline'] or '—'}{'  ⚠' if late else ''}</td>
                  <td><a href="/tache/{t['id']}" class="btn btn-xs">Voir</a></td>
                </tr>"""

            return f"""
            <div class="page-hdr">
              <div>
                <div class="page-title">Tableau de bord</div>
                <div class="page-sub">{ROLE_LABELS[role]} — Vue d'ensemble de l'équipe</div>
              </div>
              <div class="page-actions">
                <a href="/assigner" class="btn btn-primary">+ Assigner une tâche</a>
              </div>
            </div>
            <div class="stats-row">
              <div class="stat blue"><div class="stat-val blue">{nb_assignees}</div><div class="stat-lbl">Tâches assignées</div></div>
              <div class="stat amber"><div class="stat-val amber">{nb_cours}</div><div class="stat-lbl">En cours</div></div>
              <div class="stat green"><div class="stat-val green">{nb_done_t}</div><div class="stat-lbl">Terminées</div></div>
              <div class="stat"><div class="stat-val">{total_inter}</div><div class="stat-lbl">Interventions totales</div></div>
            </div>
            <div class="card">
              <div class="card-title" style="justify-content:space-between">
                <span>Dernières tâches assignées</span>
                <a href="/taches_equipe" class="btn btn-xs">Voir tout</a>
              </div>
              <div class="tbl-wrap"><table>
                <thead><tr><th>Tâche</th><th>Technicien</th><th>Priorité</th><th>Statut</th><th>Deadline</th><th></th></tr></thead>
                <tbody>{rows if rows else '<tr><td colspan="6" class="empty">Aucune tâche assignée.</td></tr>'}</tbody>
              </table></div>
            </div>"""

# ── Assigner une tâche ─────────────────────────────────────────

def page_assigner(uid, user, alert="", alert_type="ok", prefill=None):
    p = prefill or {}
    a = f'<div class="alert alert-{alert_type}">{alert}</div>' if alert else ""
    with get_db() as c:
        agents = c.execute("SELECT id,nom,role FROM users WHERE actif=1 AND role IN ('technicien','chef') ORDER BY nom").fetchall()
    agent_opts = sel_options([(str(a["id"]), f"{a['nom']} ({ROLE_LABELS[a['role']]})") for a in agents], p.get("assigne_a",""), "— Sélectionner un agent —")
    prio_opts = sel_options(PRIORITES, p.get("priorite","normale"))
    return f"""
    <div class="page-hdr">
      <div class="page-title">Assigner une tâche</div>
    </div>
    {a}
    <div class="card">
      <form method="POST" action="/assigner">
        <div class="form-group full" style="margin-bottom:14px">
          <label>Titre de la tâche *</label>
          <input type="text" name="titre" value="{p.get('titre','')}" placeholder="Ex: Audit réseau salle serveur" required>
        </div>
        <div class="form-group full" style="margin-bottom:14px">
          <label>Description / Instructions</label>
          <textarea name="description" placeholder="Décrivez en détail la tâche à effectuer...">{p.get('description','')}</textarea>
        </div>
        <div class="form-grid" style="margin-bottom:14px">
          <div class="form-group">
            <label>Assigner à *</label>
            <select name="assigne_a" required>{agent_opts}</select>
          </div>
          <div class="form-group">
            <label>Priorité</label>
            <select name="priorite">{prio_opts}</select>
          </div>
        </div>
        <div class="form-grid" style="margin-bottom:16px">
          <div class="form-group">
            <label>Deadline</label>
            <input type="date" name="deadline" value="{p.get('deadline','')}">
          </div>
          <div class="form-group">
            <label>Commentaire interne (optionnel)</label>
            <input type="text" name="commentaire" value="{p.get('commentaire','')}" placeholder="Note pour le technicien...">
          </div>
        </div>
        <div style="display:flex;gap:10px;justify-content:flex-end">
          <a href="/" class="btn">Annuler</a>
          <button type="submit" class="btn btn-primary">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" width="14" height="14"><path d="M5 13l4 4L19 7"/></svg>
            Assigner la tâche
          </button>
        </div>
      </form>
    </div>"""

# ── Tâches équipe ──────────────────────────────────────────────

def page_taches_equipe(params):
    q_agent  = params.get("agent",[""])[0]
    q_statut = params.get("statut",[""])[0]
    q_prio   = params.get("prio",[""])[0]

    sql = """SELECT t.*,u.nom as tech_nom,p.nom as par_nom FROM taches_assignees t
             JOIN users u ON u.id=t.assigne_a
             JOIN users p ON p.id=t.assigne_par WHERE 1=1"""
    args = []
    if q_agent: sql += " AND t.assigne_a=?"; args.append(q_agent)
    if q_statut: sql += " AND t.statut=?"; args.append(q_statut)
    if q_prio: sql += " AND t.priorite=?"; args.append(q_prio)
    sql += " ORDER BY CASE t.priorite WHEN 'urgente' THEN 1 WHEN 'haute' THEN 2 WHEN 'normale' THEN 3 ELSE 4 END, t.created DESC"

    with get_db() as c:
        rows = c.execute(sql, args).fetchall()
        agents = c.execute("SELECT id,nom FROM users WHERE role IN ('technicien','chef') AND actif=1 ORDER BY nom").fetchall()

    agent_opts = '<option value="">Tous les agents</option>' + "".join(
        f'<option value="{a["id"]}" {"selected" if str(a["id"])==q_agent else ""}>{a["nom"]}</option>' for a in agents)
    stat_opts = '<option value="">Tous statuts</option>' + "".join(
        f'<option value="{s}" {"selected" if s==q_statut else ""}>{s}</option>' for s in STATUTS_TACHE)
    prio_opts = '<option value="">Toutes priorités</option>' + "".join(
        f'<option value="{p}" {"selected" if p==q_prio else ""}>{p}</option>' for p in PRIORITES)

    rows_html = ""
    for t in rows:
        late = t["deadline"] and is_late(t["deadline"]) and t["statut"] != "terminée"
        initials = "".join(p[0].upper() for p in t["tech_nom"].split()[:2])
        rows_html += f"""<tr class="tr-link" onclick="location='/tache/{t['id']}'">
          <td class="mono" style="color:var(--hint);font-size:12px">#{t['id']:03d}</td>
          <td style="font-weight:600">{t['titre']}</td>
          <td><div class="assigne-chip"><div class="av av-sm">{initials}</div>{t['tech_nom']}</div></td>
          <td>{badge_prio(t['priorite'])}</td>
          <td>{badge_statut_tache(t['statut'])}</td>
          <td style="font-size:12px;{'color:var(--red)' if late else 'color:var(--muted)'}">{t['deadline'] or '—'}{'  ⚠' if late else ''}</td>
          <td style="font-size:12px;color:var(--hint)">{t['par_nom']}</td>
        </tr>"""

    return f"""
    <div class="page-hdr">
      <div class="page-title">Tâches de l'équipe <span class="tag">{len(rows)}</span></div>
      <div class="page-actions"><a href="/assigner" class="btn btn-primary">+ Assigner</a></div>
    </div>
    <form method="GET" action="/taches_equipe">
    <div class="search-row">
      <select name="agent">{agent_opts}</select>
      <select name="statut">{stat_opts}</select>
      <select name="prio">{prio_opts}</select>
      <button type="submit" class="btn btn-primary btn-sm">Filtrer</button>
      <a href="/taches_equipe" class="btn btn-sm">Réinitialiser</a>
    </div></form>
    <div class="card" style="padding:0;overflow:hidden">
      <div class="tbl-wrap"><table>
        <thead><tr><th>#</th><th>Titre</th><th>Technicien</th><th>Priorité</th><th>Statut</th><th>Deadline</th><th>Assigné par</th></tr></thead>
        <tbody>{rows_html if rows_html else '<tr><td colspan="7" class="empty">Aucune tâche.</td></tr>'}</tbody>
      </table></div>
    </div>"""

# ── Détail tâche ───────────────────────────────────────────────

def page_tache_detail(tid, uid, user, alert="", alert_type="ok"):
    with get_db() as c:
        t = c.execute("""SELECT t.*,u.nom as tech_nom,u.email as tech_email,p.nom as par_nom
            FROM taches_assignees t JOIN users u ON u.id=t.assigne_a
            JOIN users p ON p.id=t.assigne_par WHERE t.id=?""", (tid,)).fetchone()
    if not t: return "<p style='color:var(--red);padding:20px'>Tâche introuvable.</p>"
    a = f'<div class="alert alert-{alert_type}">{alert}</div>' if alert else ""
    late = t["deadline"] and is_late(t["deadline"]) and t["statut"] != "terminée"
    role = user["role"]

    actions = ""
    if t["assigne_a"] == uid:
        if t["statut"] == "assignée":
            actions += f'<form method="POST" action="/tache/{tid}/statut" style="display:inline"><input type="hidden" name="statut" value="en cours"><button class="btn btn-primary">▶ Démarrer la tâche</button></form>'
        if t["statut"] == "en cours":
            actions += f'<form method="POST" action="/tache/{tid}/statut" style="display:inline"><input type="hidden" name="statut" value="terminée"><button class="btn btn-success">✓ Marquer terminée</button></form>'
            actions += f'<form method="POST" action="/tache/{tid}/statut" style="display:inline"><input type="hidden" name="statut" value="bloquée"><button class="btn btn-danger">⚠ Signaler bloquée</button></form>'
    if role in ("directeur","chef"):
        actions += f'<a href="/tache/{tid}/edit" class="btn">Modifier</a>'
        actions += f'<form method="POST" action="/tache/{tid}/delete" style="display:inline" onsubmit="return confirm(\'Supprimer ?\')"><button class="btn btn-danger">Supprimer</button></form>'

    return f"""
    <div class="page-hdr">
      <a href="/" class="btn btn-sm">← Retour</a>
      <div style="margin-left:8px">
        <div class="page-title">Tâche <span class="tag">#{tid:03d}</span></div>
      </div>
    </div>
    {a}
    <div style="display:flex;gap:8px;margin-bottom:16px;align-items:center;flex-wrap:wrap">
      {badge_statut_tache(t['statut'])} {badge_prio(t['priorite'])}
      {f'<span class="badge b-red">⚠ En retard</span>' if late else ""}
      <div style="margin-left:auto;display:flex;gap:8px">{actions}</div>
    </div>
    <div class="card">
      <div style="font-size:18px;font-weight:700;margin-bottom:10px">{t['titre']}</div>
      {f'<p style="color:var(--muted);line-height:1.7;white-space:pre-wrap">{t["description"]}</p>' if t["description"] else ""}
      {f'<div class="alert alert-info" style="margin-top:12px">💬 {t["commentaire"]}</div>' if t["commentaire"] else ""}
      <div class="sep"></div>
      <div class="detail-grid">
        <div class="drow"><div class="d-lbl">Assigné à</div><div class="d-val" style="font-weight:600">{t['tech_nom']}</div></div>
        <div class="drow"><div class="d-lbl">Assigné par</div><div class="d-val">{t['par_nom']}</div></div>
        <div class="drow"><div class="d-lbl">Deadline</div><div class="d-val mono" style="{'color:var(--red)' if late else ''}">{t['deadline'] or '—'}</div></div>
        <div class="drow"><div class="d-lbl">Créée le</div><div class="d-val mono" style="font-size:12px">{t['created']}</div></div>
        {f'<div class="drow"><div class="d-lbl">Mis à jour</div><div class="d-val mono" style="font-size:12px">{t["updated"]}</div></div>' if t["updated"] != t["created"] else ""}
      </div>
    </div>"""

# ── Modifier tâche ─────────────────────────────────────────────

def page_tache_edit(tid):
    with get_db() as c:
        t = c.execute("SELECT * FROM taches_assignees WHERE id=?", (tid,)).fetchone()
        agents = c.execute("SELECT id,nom,role FROM users WHERE actif=1 AND role IN ('technicien','chef') ORDER BY nom").fetchall()
    if not t: return "<p>Introuvable.</p>"
    p = dict(t)
    agent_opts = sel_options([(str(a["id"]), f"{a['nom']} ({ROLE_LABELS[a['role']]})") for a in agents], str(p["assigne_a"]))
    prio_opts = sel_options(PRIORITES, p.get("priorite","normale"))
    stat_opts = sel_options(STATUTS_TACHE, p.get("statut","assignée"))
    return f"""
    <div class="page-hdr"><div class="page-title">Modifier la tâche <span class="tag">#{tid:03d}</span></div></div>
    <div class="card"><form method="POST" action="/tache/{tid}/edit">
      <div class="form-group full" style="margin-bottom:14px">
        <label>Titre *</label>
        <input type="text" name="titre" value="{p['titre']}" required>
      </div>
      <div class="form-group full" style="margin-bottom:14px">
        <label>Description</label>
        <textarea name="description">{p.get('description') or ''}</textarea>
      </div>
      <div class="form-grid" style="margin-bottom:14px">
        <div class="form-group"><label>Assigner à</label><select name="assigne_a">{agent_opts}</select></div>
        <div class="form-group"><label>Priorité</label><select name="priorite">{prio_opts}</select></div>
      </div>
      <div class="form-grid" style="margin-bottom:14px">
        <div class="form-group"><label>Statut</label><select name="statut">{stat_opts}</select></div>
        <div class="form-group"><label>Deadline</label><input type="date" name="deadline" value="{p.get('deadline') or ''}"></div>
      </div>
      <div class="form-group full" style="margin-bottom:16px">
        <label>Commentaire interne</label>
        <input type="text" name="commentaire" value="{p.get('commentaire') or ''}">
      </div>
      <div style="display:flex;gap:10px;justify-content:flex-end">
        <a href="/tache/{tid}" class="btn">Annuler</a>
        <button type="submit" class="btn btn-primary">Enregistrer</button>
      </div>
    </form></div>"""

# ── Interventions (formulaire) ─────────────────────────────────

def page_new_inter(alert="", alert_type="ok", prefill=None):
    p = prefill or {}
    a = f'<div class="alert alert-{alert_type}">{alert}</div>' if alert else ""
    dir_opts  = sel_options(get_directions(), p.get("direction",""), "— Sélectionner —")
    type_opts = sel_options(get_types_inter(), p.get("type_inter",""), "— Sélectionner —")
    stat_opts = sel_options(get_statuts_inter(), p.get("statut","Résolu"))
    return f"""
    <div class="page-hdr"><div class="page-title">Nouvelle intervention</div></div>
    {a}
    <div class="card"><form method="POST" action="/new">
      <div class="form-grid g3" style="margin-bottom:14px">
        <div class="form-group"><label>Date *</label>
          <input type="date" name="date_inter" value="{p.get('date_inter', date.today().isoformat())}" required></div>
        <div class="form-group"><label>Heure début</label>
          <input type="time" name="heure_debut" value="{p.get('heure_debut','')}"></div>
        <div class="form-group"><label>Heure fin</label>
          <input type="time" name="heure_fin" value="{p.get('heure_fin','')}"></div>
      </div>
      <div class="form-grid" style="margin-bottom:14px">
        <div class="form-group"><label>Direction / Service *</label>
          <select name="direction" required>{dir_opts}</select></div>
        <div class="form-group"><label>Type d'intervention *</label>
          <select name="type_inter" required>{type_opts}</select></div>
      </div>
      <div class="form-grid" style="margin-bottom:14px">
        <div class="form-group"><label>Utilisateur concerné *</label>
          <input type="text" name="utilisateur" value="{p.get('utilisateur','')}" placeholder="Nom Prénom" required></div>
        <div class="form-group"><label>Poste / Équipement</label>
          <input type="text" name="poste" value="{p.get('poste','')}" placeholder="ex: PC-DG-01"></div>
      </div>
      <div class="form-group full" style="margin-bottom:14px"><label>Tâches effectuées *</label>
        <textarea name="taches" required placeholder="Décrivez les actions effectuées...">{p.get('taches','')}</textarea></div>
      <div class="form-grid" style="margin-bottom:16px">
        <div class="form-group"><label>Statut</label>
          <select name="statut">{stat_opts}</select></div>
        <div class="form-group"><label>Observations</label>
          <input type="text" name="observations" value="{p.get('observations','')}" placeholder="Remarques..."></div>
      </div>
      <div style="display:flex;gap:10px;justify-content:flex-end">
        <a href="/" class="btn">Annuler</a>
        <button type="submit" class="btn btn-primary">✓ Enregistrer l'intervention</button>
      </div>
    </form></div>"""

# ── Historique ────────────────────────────────────────────────

def page_history(params, uid, role):
    q_dir    = params.get("direction",[""])[0]
    q_tech   = params.get("tech",[""])[0]
    q_from   = params.get("date_from",[""])[0]
    q_to     = params.get("date_to",[""])[0]
    q_search = params.get("search",[""])[0].strip().lower()
    q_statut = params.get("statut",[""])[0]

    sql = """SELECT i.*,u.nom as tech_nom FROM interventions i
             JOIN users u ON u.id=i.technicien_id WHERE 1=1"""
    args = []
    if role == "technicien":
        sql += " AND i.technicien_id=?"; args.append(uid)
    if q_dir:    sql += " AND i.direction=?";    args.append(q_dir)
    if q_from:   sql += " AND i.date_inter>=?";  args.append(q_from)
    if q_to:     sql += " AND i.date_inter<=?";  args.append(q_to)
    if q_statut: sql += " AND i.statut=?";       args.append(q_statut)
    sql += " ORDER BY i.date_inter DESC, i.id DESC"

    with get_db() as c:
        rows = c.execute(sql, args).fetchall()
        techs = c.execute("SELECT id,nom FROM users ORDER BY nom").fetchall()

    if q_search:
        rows = [r for r in rows if q_search in r["utilisateur"].lower()
                or q_search in r["taches"].lower() or q_search in r["direction"].lower()
                or q_search in r["tech_nom"].lower()]
    if q_tech and role != "technicien":
        rows = [r for r in rows if str(r["technicien_id"]) == q_tech]

    dir_opts  = '<option value="">Toutes directions</option>' + "".join(
        f'<option value="{d}" {"selected" if d==q_dir else ""}>{d}</option>' for d in get_directions())
    tech_opts = '<option value="">Tous techniciens</option>' + "".join(
        f'<option value="{t["id"]}" {"selected" if str(t["id"])==q_tech else ""}>{t["nom"]}</option>' for t in techs)
    stat_opts = '<option value="">Tous statuts</option>' + "".join(
        f'<option value="{s}" {"selected" if s==q_statut else ""}>{s}</option>' for s in get_statuts_inter())

    sc_map = {"Résolu":"b-green","En cours":"b-amber","Non résolu":"b-red"}
    rows_html = ""
    for r in rows:
        sc = sc_map.get(r["statut"], "b-gray")
        rows_html += f"""<tr class="tr-link" onclick="location='/intervention/{r['id']}'">
          <td class="mono" style="color:var(--hint);font-size:12px">#{r['id']:04d}</td>
          <td><div style="font-weight:500">{r['date_inter']}</div>
            {'<div style="font-size:11px;color:var(--hint)">'+r["heure_debut"]+'–'+r["heure_fin"]+'</div>' if r["heure_debut"] and r["heure_fin"] else ''}</td>
          <td style="font-size:13px">{r['direction']}</td>
          <td><span style="font-weight:500">{r['utilisateur']}</span>
            {'<div style="font-size:11.5px;color:var(--hint)">'+r["poste"]+'</div>' if r["poste"] else ''}</td>
          <td style="color:var(--muted);font-size:13px">{r['type_inter']}</td>
          <td style="font-size:13px;max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{r['taches'][:55]}{'…' if len(r['taches'])>55 else ''}</td>
          <td><span class="badge {sc}">{r['statut']}</span></td>
          <td style="color:var(--muted);font-size:12px">{r['tech_nom']}</td>
        </tr>"""

    tech_filter = "" if role == "technicien" else f'<select name="tech">{tech_opts}</select>'
    return f"""
    <div class="page-hdr">
      <div class="page-title">Historique <span class="tag">{len(rows)}</span></div>
    </div>
    <form method="GET" action="/history">
    <div class="search-row">
      <input type="text" name="search" value="{q_search}" placeholder="Rechercher...">
      <select name="direction">{dir_opts}</select>
      {tech_filter}
      <select name="statut">{stat_opts}</select>
      <input type="date" name="date_from" value="{q_from}" style="width:140px">
      <input type="date" name="date_to" value="{q_to}" style="width:140px">
      <button type="submit" class="btn btn-primary btn-sm">Filtrer</button>
      <a href="/history" class="btn btn-sm">Reset</a>
    </div></form>
    <div class="card" style="padding:0;overflow:hidden">
      <div class="tbl-wrap"><table>
        <thead><tr><th>#</th><th>Date</th><th>Direction</th><th>Utilisateur</th><th>Type</th><th>Tâches</th><th>Statut</th><th>Technicien</th></tr></thead>
        <tbody>{rows_html if rows_html else '<tr><td colspan="8" class="empty">Aucun résultat.</td></tr>'}</tbody>
      </table></div>
    </div>"""

# ── Détail intervention ────────────────────────────────────────

def page_inter_detail(iid, uid, user):
    with get_db() as c:
        r = c.execute("""SELECT i.*,u.nom as tech_nom FROM interventions i
            JOIN users u ON u.id=i.technicien_id WHERE i.id=?""", (iid,)).fetchone()
    if not r: return "<p style='color:var(--red)'>Introuvable.</p>"
    sc_map = {"Résolu":"b-green","En cours":"b-amber","Non résolu":"b-red"}
    sc = sc_map.get(r["statut"],"b-gray")
    dur = f'{r["heure_debut"]} → {r["heure_fin"]}' if r["heure_debut"] and r["heure_fin"] else (r["heure_debut"] or "—")
    can_edit = user["role"] in ("directeur","chef") or r["technicien_id"]==uid
    return f"""
    <div class="page-hdr">
      <a href="/history" class="btn btn-sm">← Retour</a>
      <div style="margin-left:8px"><div class="page-title">Intervention <span class="tag">#{iid:04d}</span></div></div>
      <div class="page-actions">
        {'<a href="/intervention/'+str(iid)+'/edit" class="btn btn-sm">Modifier</a>' if can_edit else ''}
        {'<form method="POST" action="/intervention/'+str(iid)+'/delete" style="display:inline" onsubmit="return confirm(\'Supprimer ?\')"><button class="btn btn-sm btn-danger">Supprimer</button></form>' if can_edit else ''}
      </div>
    </div>
    <div style="display:flex;gap:8px;margin-bottom:16px"><span class="badge {sc}" style="font-size:13px;padding:4px 12px">{r['statut']}</span></div>
    <div class="card">
      <div class="detail-grid">
        <div class="drow"><div class="d-lbl">Date</div><div class="d-val mono">{r['date_inter']}</div></div>
        <div class="drow"><div class="d-lbl">Horaires</div><div class="d-val mono">{dur}</div></div>
        <div class="drow"><div class="d-lbl">Direction</div><div class="d-val">{r['direction']}</div></div>
        <div class="drow"><div class="d-lbl">Type</div><div class="d-val">{r['type_inter']}</div></div>
        <div class="drow"><div class="d-lbl">Utilisateur</div><div class="d-val" style="font-weight:600">{r['utilisateur']}</div></div>
        <div class="drow"><div class="d-lbl">Poste</div><div class="d-val mono">{r['poste'] or '—'}</div></div>
        <div class="drow full"><div class="d-lbl">Tâches effectuées</div><div class="d-val" style="white-space:pre-wrap;line-height:1.7">{r['taches']}</div></div>
        <div class="drow full"><div class="d-lbl">Observations</div><div class="d-val" style="color:var(--muted)">{r['observations'] or '—'}</div></div>
        <div class="drow"><div class="d-lbl">Technicien</div><div class="d-val">{r['tech_nom']}</div></div>
        <div class="drow"><div class="d-lbl">Enregistré</div><div class="d-val mono" style="font-size:12px">{r['created']}</div></div>
      </div>
    </div>"""

# ── Stats ──────────────────────────────────────────────────────

def page_stats():
    with get_db() as c:
        total = c.execute("SELECT COUNT(*) FROM interventions").fetchone()[0]
        by_dir  = c.execute("SELECT direction,COUNT(*) n FROM interventions GROUP BY direction ORDER BY n DESC").fetchall()
        by_type = c.execute("SELECT type_inter,COUNT(*) n FROM interventions GROUP BY type_inter ORDER BY n DESC LIMIT 8").fetchall()
        by_tech = c.execute("SELECT u.nom,COUNT(*) n FROM interventions i JOIN users u ON u.id=i.technicien_id GROUP BY i.technicien_id ORDER BY n DESC").fetchall()
        by_stat = c.execute("SELECT statut,COUNT(*) n FROM interventions GROUP BY statut").fetchall()
        by_month= c.execute("SELECT strftime('%Y-%m',date_inter) mo,COUNT(*) n FROM interventions GROUP BY mo ORDER BY mo DESC LIMIT 6").fetchall()

    def bars(data, max_n, color):
        if not max_n: return ""
        return "".join(f"""<div style="display:flex;align-items:center;gap:10px;margin-bottom:9px">
          <div style="width:155px;font-size:12.5px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">{r[0]}</div>
          <div style="flex:1;background:var(--surf2);border-radius:4px;height:7px;overflow:hidden">
            <div style="width:{round(r['n']/max_n*100)}%;height:100%;background:{color};border-radius:4px"></div>
          </div>
          <div class="mono" style="font-size:12px;min-width:24px;text-align:right">{r['n']}</div>
        </div>""" for r in data)

    stat_colors = {"Résolu":"var(--green)","En cours":"var(--amber)","Non résolu":"var(--red)"}
    stat_html = "".join(f"""<div style="display:flex;align-items:center;gap:10px;margin-bottom:8px">
      <div style="width:8px;height:8px;border-radius:50%;background:{stat_colors.get(s['statut'],'var(--acc)')};flex-shrink:0"></div>
      <div style="flex:1;font-size:13px">{s['statut']}</div>
      <div class="mono">{s['n']}</div>
      <div style="font-size:12px;color:var(--hint);min-width:32px;text-align:right">{round(s['n']/total*100) if total else 0}%</div>
    </div>""" for s in by_stat)

    max_m = max((r["n"] for r in by_month), default=1)
    month_html = "".join(f"""<div style="display:flex;align-items:center;gap:10px;margin-bottom:8px">
      <div class="mono" style="width:68px;font-size:12px;color:var(--muted)">{m['mo']}</div>
      <div style="flex:1;background:var(--surf2);border-radius:4px;height:7px;overflow:hidden">
        <div style="width:{round(m['n']/max_m*100)}%;height:100%;background:var(--acc);border-radius:4px"></div>
      </div>
      <div class="mono" style="font-size:12px;min-width:24px;text-align:right">{m['n']}</div>
    </div>""" for m in reversed(list(by_month)))

    return f"""
    <div class="page-hdr"><div class="page-title">Statistiques</div></div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:14px">
      <div class="card"><div class="card-title">Par direction</div>{bars(by_dir, by_dir[0]['n'] if by_dir else 1, 'var(--acc)')}</div>
      <div class="card"><div class="card-title">Par type d'intervention</div>{bars(by_type, by_type[0]['n'] if by_type else 1, 'var(--purple)')}</div>
      <div class="card"><div class="card-title">Par technicien</div>{bars(by_tech, by_tech[0]['n'] if by_tech else 1, 'var(--green)')}</div>
      <div class="card">
        <div class="card-title">Statuts</div>{stat_html}
        <div class="sep"></div>
        <div class="card-title">Par mois</div>{month_html}
      </div>
    </div>"""

# ── Équipe (directeur seulement) ───────────────────────────────

def page_equipe(alert="", alert_type="ok"):
    a = f'<div class="alert alert-{alert_type}">{alert}</div>' if alert else ""
    with get_db() as c:
        users = c.execute("SELECT * FROM users ORDER BY role,nom").fetchall()
    rows = ""
    for u in users:
        initials = "".join(p[0].upper() for p in str(u["nom"]).split()[:2])
        rc = ROLE_COLORS.get(u["role"],"#888")
        role_sel = "".join(
            f'<option value="{r}" {"selected" if r==u["role"] else ""}>{ROLE_LABELS[r]}</option>'
            for r in ["technicien","chef","directeur"])
        rows += f"""<tr>
          <td><div style="display:flex;align-items:center;gap:10px">
            <div class="av av-sm">{initials}</div>
            <span style="font-weight:600">{u['nom']}</span>
          </div></td>
          <td style="color:var(--muted);font-size:13px">{u['email']}</td>
          <td>
            <form method="POST" action="/equipe/{u['id']}/role" style="display:inline">
              <select name="role" onchange="this.form.submit()"
                style="font-size:12px;padding:3px 7px;border-radius:var(--r);
                background:rgba(255,255,255,.06);border:1px solid var(--border2);color:{rc}">
                {role_sel}
              </select>
            </form>
          </td>
          <td><span class="badge {'b-green' if u['actif'] else 'b-red'}">{'Actif' if u['actif'] else 'Désactivé'}</span></td>
          <td style="font-size:12px;color:var(--hint)">{u['created'][:10]}</td>
          <td style="display:flex;gap:6px">
            <form method="POST" action="/equipe/{u['id']}/toggle">
              <button class="btn btn-xs {'btn-danger' if u['actif'] else 'btn-success'}">{'Désactiver' if u['actif'] else 'Activer'}</button>
            </form>
            <form method="POST" action="/equipe/{u['id']}/delete"
              onsubmit="return confirm('Supprimer définitivement ce membre ?')">
              <button class="btn btn-xs btn-danger">✕</button>
            </form>
          </td>
        </tr>"""
    role_opts = sel_options([("technicien","Technicien"),("chef","Chef d'équipe"),("directeur","Directeur")])
    return f"""
    <div class="page-hdr"><div class="page-title">Gestion de l'équipe</div>
      <div class="page-actions"><a href="/parametres" class="btn btn-sm">⚙ Paramètres</a></div>
    </div>
    {a}
    <div class="card">
      <div class="card-title">Membres de l'équipe</div>
      <div class="tbl-wrap"><table>
        <thead><tr><th>Nom</th><th>Email</th><th>Rôle</th><th>Statut</th><th>Créé le</th><th>Actions</th></tr></thead>
        <tbody>{rows if rows else '<tr><td colspan="6" class="empty">Aucun membre.</td></tr>'}</tbody>
      </table></div>
    </div>
    <div class="card">
      <div class="card-title">Ajouter un membre</div>
      <form method="POST" action="/equipe/ajouter">
        <div class="form-grid g3" style="margin-bottom:14px">
          <div class="form-group"><label>Nom complet</label><input type="text" name="nom" required></div>
          <div class="form-group"><label>Email</label><input type="email" name="email" required></div>
          <div class="form-group"><label>Mot de passe temporaire</label><input type="password" name="password" minlength="6" required></div>
        </div>
        <div class="form-grid" style="margin-bottom:14px">
          <div class="form-group"><label>Rôle</label><select name="role">{role_opts}</select></div>
        </div>
        <button type="submit" class="btn btn-primary">+ Ajouter le membre</button>
      </form>
    </div>"""

# ── Paramètres (directions, types, statuts) ────────────────────

def page_parametres(alert="", alert_type="ok"):
    a = f'<div class="alert alert-{alert_type}">{alert}</div>' if alert else ""
    dirs  = get_directions()
    types = get_types_inter()
    stats = get_statuts_inter()

    def render_list(items, categorie, label_titre, label_ajouter):
        rows = ""
        for item in items:
            nb_use = 0
            with get_db() as c:
                if categorie == "direction":
                    nb_use = c.execute("SELECT COUNT(*) FROM interventions WHERE direction=?", (item,)).fetchone()[0]
                elif categorie == "type_inter":
                    nb_use = c.execute("SELECT COUNT(*) FROM interventions WHERE type_inter=?", (item,)).fetchone()[0]
            can_del = nb_use == 0
            rows += f"""<div style="display:flex;align-items:center;gap:8px;padding:8px 0;
              border-bottom:1px solid var(--border)">
              <span style="flex:1;font-size:13.5px">{item}</span>
              {'<span style="font-size:11px;color:var(--hint)">'+str(nb_use)+' usage(s)</span>' if nb_use > 0 else ''}
              <form method="POST" action="/parametres/supprimer" style="display:inline"
                onsubmit="return confirm('Supprimer «{item}» ?')">
                <input type="hidden" name="categorie" value="{categorie}">
                <input type="hidden" name="valeur" value="{item}">
                <button class="btn btn-xs {'btn-danger' if can_del else ''}"
                  {'disabled title="Utilisé dans des interventions"' if not can_del else ''}>✕</button>
              </form>
            </div>"""
        return f"""<div class="card">
          <div class="card-title">{label_titre} <span class="tag">{len(items)}</span></div>
          <div style="margin-bottom:12px">{rows if rows else '<div class="empty" style="padding:20px">Aucun élément.</div>'}</div>
          <form method="POST" action="/parametres/ajouter" style="display:flex;gap:8px;align-items:center">
            <input type="hidden" name="categorie" value="{categorie}">
            <input type="text" name="valeur" placeholder="{label_ajouter}" required
              style="flex:1">
            <button type="submit" class="btn btn-primary btn-sm">+ Ajouter</button>
          </form>
        </div>"""

    return f"""
    <div class="page-hdr">
      <a href="/equipe" class="btn btn-sm">← Équipe</a>
      <div style="margin-left:8px"><div class="page-title">Paramètres de la plateforme</div>
      <div class="page-sub">Gérez les listes utilisées dans les formulaires</div></div>
    </div>
    {a}
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px">
      {render_list(dirs,  "direction",  "Directions / Services", "Ex : Direction des Achats")}
      {render_list(types, "type_inter", "Types d'intervention",  "Ex : Sauvegarde données")}
    </div>
    {render_list(stats, "statut_inter", "Statuts d'intervention", "Ex : En attente validation")}
    """



# ── Notifications ──────────────────────────────────────────────

def page_notifs(uid):
    with get_db() as c:
        notifs = c.execute("SELECT * FROM notifications WHERE user_id=? ORDER BY created DESC", (uid,)).fetchall()
        c.execute("UPDATE notifications SET lu=1 WHERE user_id=?", (uid,))
    items = ""
    for n in notifs:
        items += f"""<div class="notif-item {'unread' if not n['lu'] else ''}">
          <div class="notif-nd {'read' if n['lu'] else ''}"></div>
          <div>
            <div class="notif-msg">{n['message']}</div>
            <div class="notif-time">{n['created'][:16]}</div>
            {f'<a href="{n["lien"]}" class="btn btn-xs" style="margin-top:6px">Voir</a>' if n["lien"] else ''}
          </div>
        </div>"""
    return f"""
    <div class="page-hdr"><div class="page-title">Notifications</div></div>
    <div class="card" style="padding:0;overflow:hidden">
      {'<div class="notif-list">'+items+'</div>' if items else '<div class="empty">Aucune notification.</div>'}
    </div>"""

# ══════════════════════════════════════════════════════════════
#  SERVEUR HTTP
# ══════════════════════════════════════════════════════════════

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args): pass

    def html(self, content, code=200, headers=None):
        b = content.encode()
        self.send_response(code)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        if headers:
            for k,v in headers.items(): self.send_header(k,v)
        self.end_headers()
        self.wfile.write(b)

    def redir(self, loc, cookie=None):
        self.send_response(302)
        self.send_header("Location", loc)
        if cookie: self.send_header("Set-Cookie", cookie)
        self.end_headers()

    def body(self):
        l = int(self.headers.get("Content-Length",0))
        return parse_qs(self.rfile.read(l).decode(), keep_blank_values=True) if l else {}

    def auth(self):
        uid = check_session(self.headers.get("Cookie",""))
        if not uid:
            # Rediriger vers /setup si aucun utilisateur
            with get_db() as c:
                nb = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            if nb == 0:
                self.redir("/setup")
            else:
                self.redir("/login")
            return None, None
        user = get_user(uid)
        if not user or not user["actif"]: self.redir("/login"); return None, None
        return uid, user

    def require_role(self, user, roles):
        if user["role"] not in roles:
            self.html("<p style='padding:20px;color:var(--red)'>Accès refusé.</p>", 403)
            return False
        return True

    def nc(self, uid): return count_notifs(uid)

    def do_GET(self):
        parsed = urlparse(self.path)
        path   = parsed.path
        params = parse_qs(parsed.query)

        # Public
        if path == "/setup":
            with get_db() as c:
                nb = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            if nb > 0: return self.redir("/login")  # déjà configuré
            return self.html(base("Configuration initiale", page_setup()))
        if path == "/login":
            with get_db() as c:
                nb = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            if nb == 0: return self.redir("/setup")  # forcer la configuration
            return self.html(base("Connexion", page_login()))
        if path == "/register": return self.html(base("Inscription", page_register()))
        if path == "/logout":
            return self.redir("/login","session=; Path=/; Max-Age=0")

        uid, user = self.auth()
        if not uid: return
        nc = self.nc(uid)

        if path in ("/", "/dashboard"):
            return self.html(base("Dashboard", page_dashboard(uid, user, nc), user, "dash", nc))
        if path == "/new":
            return self.html(base("Nouvelle intervention", page_new_inter(), user, "new", nc))
        if path == "/history":
            return self.html(base("Historique", page_history(params, uid, user["role"]), user, "hist", nc))
        if path == "/stats":
            return self.html(base("Statistiques", page_stats(), user, "stats", nc))
        if path == "/notifications":
            return self.html(base("Notifications", page_notifs(uid), user, "notifs", 0))
        if path == "/assigner":
            if not self.require_role(user, ["directeur","chef"]): return
            return self.html(base("Assigner", page_assigner(uid, user), user, "assigner", nc))
        if path == "/taches_equipe":
            if not self.require_role(user, ["directeur","chef"]): return
            return self.html(base("Tâches équipe", page_taches_equipe(params), user, "taches_eq", nc))
        if path == "/equipe":
            if not self.require_role(user, ["directeur"]): return
            return self.html(base("Équipe", page_equipe(), user, "equipe", nc))
        if path == "/parametres":
            if not self.require_role(user, ["directeur"]): return
            return self.html(base("Paramètres", page_parametres(), user, "equipe", nc))

        m = re.match(r'^/tache/(\d+)$', path)
        if m:
            tid = int(m.group(1))
            return self.html(base(f"Tâche #{tid:03d}", page_tache_detail(tid, uid, user), user, "", nc))
        m = re.match(r'^/tache/(\d+)/edit$', path)
        if m:
            tid = int(m.group(1))
            if not self.require_role(user, ["directeur","chef"]): return
            return self.html(base(f"Modifier tâche", page_tache_edit(tid), user, "", nc))
        m = re.match(r'^/intervention/(\d+)$', path)
        if m:
            iid = int(m.group(1))
            return self.html(base(f"Intervention #{iid:04d}", page_inter_detail(iid, uid, user), user, "hist", nc))
        m = re.match(r'^/intervention/(\d+)/edit$', path)
        if m:
            iid = int(m.group(1))
            with get_db() as c:
                r = c.execute("SELECT * FROM interventions WHERE id=?", (iid,)).fetchone()
            if r: return self.html(base("Modifier", page_new_inter(prefill=dict(r)), user, "hist", nc))

        self.html("<p style='padding:40px;color:var(--red)'>404 — Page introuvable</p>", 404)

    def do_POST(self):
        path = urlparse(self.path).path
        data = self.body()

        # Setup initial
        if path == "/setup":
            with get_db() as c:
                nb = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            if nb > 0: return self.redir("/login")
            nom = g(data,"nom"); email = g(data,"email").lower()
            pw  = g(data,"password"); pw2 = g(data,"password2")
            if not nom or not email or not pw:
                return self.html(base("Configuration initiale", page_setup("Tous les champs sont obligatoires.")))
            if pw != pw2:
                return self.html(base("Configuration initiale", page_setup("Les mots de passe ne correspondent pas.")))
            if len(pw) < 6:
                return self.html(base("Configuration initiale", page_setup("Le mot de passe doit faire au moins 6 caractères.")))
            with get_db() as c:
                c.execute("INSERT INTO users(nom,email,password,role) VALUES(?,?,?,?)",
                          (nom, email, hash_pw(pw), "directeur"))
                uid2 = c.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()["id"]
            return self.redir("/", make_session(uid2))

        # Auth
        if path == "/login":
            email = unquote_plus(data.get("email",[""])[0]).strip().lower()
            pw    = unquote_plus(data.get("password",[""])[0])
            with get_db() as c:
                u = c.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if u and u["password"] == hash_pw(pw) and u["actif"]:
                return self.redir("/", make_session(u["id"]))
            return self.html(base("Connexion", page_login("Email ou mot de passe incorrect.")))

        if path == "/register":
            nom = g(data,"nom"); email = g(data,"email").lower()
            pw  = g(data,"password")
            if not nom or not email or not pw:
                return self.html(base("Inscription", page_register("Tous les champs sont requis.")))
            with get_db() as c:
                if c.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
                    return self.html(base("Inscription", page_register("Email déjà utilisé.")))
                # Le premier compte créé devient automatiquement Directeur
                nb_users = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
                role2 = "directeur" if nb_users == 0 else "technicien"
                c.execute("INSERT INTO users(nom,email,password,role) VALUES(?,?,?,?)", (nom,email,hash_pw(pw),role2))
                uid2 = c.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()["id"]
            return self.redir("/", make_session(uid2))

        uid, user = self.auth()
        if not uid: return

        # Assigner tâche
        if path == "/assigner":
            if user["role"] not in ("directeur","chef"):
                return self.redir("/")
            titre      = g(data,"titre")
            desc       = g(data,"description")
            assigne_a  = g(data,"assigne_a")
            priorite   = g(data,"priorite") or "normale"
            deadline   = g(data,"deadline")
            commentaire= g(data,"commentaire")
            if not titre or not assigne_a:
                pf = {"titre":titre,"description":desc,"assigne_a":assigne_a,
                      "priorite":priorite,"deadline":deadline,"commentaire":commentaire}
                nc = self.nc(uid)
                return self.html(base("Assigner",
                    page_assigner(uid, user, "Titre et technicien sont obligatoires.","err",pf),
                    user, "assigner", nc))
            with get_db() as c:
                c.execute("""INSERT INTO taches_assignees(titre,description,priorite,deadline,assigne_par,assigne_a,commentaire)
                    VALUES(?,?,?,?,?,?,?)""",
                    (titre,desc or None,priorite,deadline or None,uid,int(assigne_a),commentaire or None))
                tid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
            notifier(int(assigne_a),
                f"📋 Nouvelle tâche assignée par {user['nom']} : «{titre}»", f"/tache/{tid}")
            return self.redir(f"/tache/{tid}")

        # Modifier tâche
        m = re.match(r'^/tache/(\d+)/edit$', path)
        if m:
            tid = int(m.group(1))
            if user["role"] not in ("directeur","chef"): return self.redir("/")
            with get_db() as c:
                old = c.execute("SELECT * FROM taches_assignees WHERE id=?", (tid,)).fetchone()
                c.execute("""UPDATE taches_assignees SET titre=?,description=?,priorite=?,deadline=?,
                    statut=?,commentaire=?,assigne_a=?,updated=datetime('now') WHERE id=?""",
                    (g(data,"titre"), g(data,"description") or None, g(data,"priorite"),
                     g(data,"deadline") or None, g(data,"statut"), g(data,"commentaire") or None,
                     int(g(data,"assigne_a") or old["assigne_a"]), tid))
            return self.redir(f"/tache/{tid}")

        # Supprimer tâche
        m = re.match(r'^/tache/(\d+)/delete$', path)
        if m:
            tid = int(m.group(1))
            if user["role"] not in ("directeur","chef"): return self.redir("/")
            with get_db() as c:
                c.execute("DELETE FROM taches_assignees WHERE id=?", (tid,))
            return self.redir("/taches_equipe")

        # Mettre à jour statut tâche (technicien)
        m = re.match(r'^/tache/(\d+)/statut$', path)
        if m:
            tid = int(m.group(1))
            new_statut = g(data,"statut")
            with get_db() as c:
                t = c.execute("SELECT * FROM taches_assignees WHERE id=?", (tid,)).fetchone()
                if t and (t["assigne_a"]==uid or user["role"] in ("directeur","chef")):
                    c.execute("UPDATE taches_assignees SET statut=?,updated=datetime('now') WHERE id=?",
                              (new_statut, tid))
                    # Notifier le supérieur
                    msg_map = {"en cours": f"▶ {user['nom']} a démarré : «{t['titre']}»",
                               "terminée": f"✅ {user['nom']} a terminé : «{t['titre']}»",
                               "bloquée":  f"⚠ {user['nom']} a bloqué : «{t['titre']}»"}
                    if new_statut in msg_map and t["assigne_par"] != uid:
                        notifier(t["assigne_par"], msg_map[new_statut], f"/tache/{tid}")
            return self.redir(f"/tache/{tid}")

        # Nouvelle intervention
        if path == "/new":
            fields = {k: g(data,k) for k in ["date_inter","heure_debut","heure_fin","direction",
                      "utilisateur","poste","type_inter","taches","statut","observations"]}
            if not all([fields["date_inter"],fields["direction"],fields["utilisateur"],
                        fields["type_inter"],fields["taches"]]):
                nc = self.nc(uid)
                return self.html(base("Nouvelle intervention",
                    page_new_inter("Veuillez remplir tous les champs obligatoires (*).", "err", fields),
                    user, "new", nc))
            with get_db() as c:
                c.execute("""INSERT INTO interventions
                    (date_inter,heure_debut,heure_fin,direction,utilisateur,poste,type_inter,taches,statut,observations,technicien_id)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (fields["date_inter"],fields["heure_debut"] or None,fields["heure_fin"] or None,
                     fields["direction"],fields["utilisateur"],fields["poste"] or None,
                     fields["type_inter"],fields["taches"],fields["statut"] or "Résolu",
                     fields["observations"] or None, uid))
                iid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
            return self.redir(f"/intervention/{iid}")

        # Modifier intervention
        m = re.match(r'^/intervention/(\d+)/edit$', path)
        if m:
            iid = int(m.group(1))
            fields = {k: g(data,k) for k in ["date_inter","heure_debut","heure_fin","direction",
                      "utilisateur","poste","type_inter","taches","statut","observations"]}
            with get_db() as c:
                c.execute("""UPDATE interventions SET date_inter=?,heure_debut=?,heure_fin=?,direction=?,
                    utilisateur=?,poste=?,type_inter=?,taches=?,statut=?,observations=? WHERE id=?""",
                    (fields["date_inter"],fields["heure_debut"] or None,fields["heure_fin"] or None,
                     fields["direction"],fields["utilisateur"],fields["poste"] or None,
                     fields["type_inter"],fields["taches"],fields["statut"],
                     fields["observations"] or None, iid))
            return self.redir(f"/intervention/{iid}")

        # Supprimer intervention
        m = re.match(r'^/intervention/(\d+)/delete$', path)
        if m:
            iid = int(m.group(1))
            with get_db() as c:
                c.execute("DELETE FROM interventions WHERE id=?", (iid,))
            return self.redir("/history")

        # Gestion équipe
        if path == "/equipe/ajouter":
            if user["role"] != "directeur": return self.redir("/")
            nom = g(data,"nom"); email = g(data,"email").lower()
            pw = g(data,"password"); role2 = g(data,"role") or "technicien"
            nc = self.nc(uid)
            with get_db() as c:
                if c.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
                    return self.html(base("Équipe", page_equipe("Email déjà utilisé.","err"), user,"equipe",nc))
                c.execute("INSERT INTO users(nom,email,password,role) VALUES(?,?,?,?)",
                          (nom,email,hash_pw(pw),role2))
            return self.html(base("Équipe", page_equipe(f"✓ {nom} ajouté avec succès.","ok"), user,"equipe",nc))

        m = re.match(r'^/equipe/(\d+)/toggle$', path)
        if m:
            if user["role"] != "directeur": return self.redir("/")
            uid2 = int(m.group(1))
            with get_db() as c:
                c.execute("UPDATE users SET actif=1-actif WHERE id=?", (uid2,))
            return self.redir("/equipe")

        m = re.match(r'^/equipe/(\d+)/role$', path)
        if m:
            if user["role"] != "directeur": return self.redir("/")
            uid2 = int(m.group(1))
            new_role = g(data,"role")
            if new_role in ("directeur","chef","technicien"):
                with get_db() as c:
                    c.execute("UPDATE users SET role=? WHERE id=?", (new_role, uid2))
            return self.redir("/equipe")

        m = re.match(r'^/equipe/(\d+)/delete$', path)
        if m:
            if user["role"] != "directeur": return self.redir("/")
            uid2 = int(m.group(1))
            if uid2 == uid:
                nc = self.nc(uid)
                return self.html(base("Équipe",
                    page_equipe("Vous ne pouvez pas supprimer votre propre compte.", "err"),
                    user, "equipe", nc))
            with get_db() as c:
                c.execute("DELETE FROM users WHERE id=?", (uid2,))
            return self.redir("/equipe")

        if path == "/parametres/ajouter":
            if user["role"] != "directeur": return self.redir("/")
            categorie = g(data,"categorie")
            valeur    = g(data,"valeur").strip()
            nc = self.nc(uid)
            if not valeur or categorie not in ("direction","type_inter","statut_inter"):
                return self.html(base("Paramètres", page_parametres("Valeur invalide.","err"), user,"equipe",nc))
            with get_db() as c:
                if c.execute("SELECT 1 FROM parametres WHERE categorie=? AND valeur=?", (categorie,valeur)).fetchone():
                    return self.html(base("Paramètres", page_parametres(f'«{valeur}» existe déjà dans cette liste.','err'), user,"equipe",nc))
                max_ordre = c.execute("SELECT MAX(ordre) FROM parametres WHERE categorie=?", (categorie,)).fetchone()[0] or 0
                c.execute("INSERT OR IGNORE INTO parametres(categorie,valeur,ordre) VALUES(?,?,?)", (categorie,valeur,max_ordre+1))
            return self.html(base("Paramètres", page_parametres(f'✓ «{valeur}» ajouté.','ok'), user,"equipe",nc))

        if path == "/parametres/supprimer":
            if user["role"] != "directeur": return self.redir("/")
            categorie = g(data,"categorie")
            valeur    = g(data,"valeur")
            nc = self.nc(uid)
            with get_db() as c:
                c.execute("DELETE FROM parametres WHERE categorie=? AND valeur=?", (categorie,valeur))
            return self.html(base("Paramètres", page_parametres(f'✓ «{valeur}» supprimé.','ok'), user,"equipe",nc))

        self.redir("/")

# ══════════════════════════════════════════════════════════════
#  WSGI (pour Render/Gunicorn) + HTTP (pour local)
# ══════════════════════════════════════════════════════════════

def app(environ, start_response):
    """Interface WSGI compatible gunicorn / Render."""
    from io import BytesIO
    method  = environ["REQUEST_METHOD"]
    path    = environ.get("PATH_INFO", "/")
    qs      = environ.get("QUERY_STRING", "")
    cookie  = environ.get("HTTP_COOKIE", "")
    content_len = int(environ.get("CONTENT_LENGTH") or 0)
    body_raw    = environ["wsgi.input"].read(content_len) if content_len else b""

    # Reconstruire un objet "request-like" pour réutiliser Handler
    class FakeRequest:
        pass

    status_code  = [200]
    headers_out  = {}
    body_out     = [b""]

    class WSGIHandler(Handler):
        def __init__(self):
            pass
        def send_response(self, code):
            status_code[0] = code
        def send_header(self, k, v):
            headers_out[k] = v
        def end_headers(self):
            pass
        def wfile_write(self, data):
            body_out[0] = data

        @property
        def path(self):
            return path + ("?" + qs if qs else "")

        @property
        def headers(self):
            class H:
                def get(self_, k, d=""):
                    if k == "Cookie":      return cookie
                    if k == "Content-Length": return str(content_len)
                    return d
            return H()

        @property
        def rfile(self):
            return BytesIO(body_raw)

        def html(self, content, code=200, hdrs=None):
            status_code[0] = code
            if hdrs:
                headers_out.update(hdrs)
            body_out[0] = content.encode()

        def redir(self, loc, cookie_val=None):
            status_code[0] = 302
            headers_out["Location"] = loc
            if cookie_val:
                headers_out["Set-Cookie"] = cookie_val
            body_out[0] = b""

    h = WSGIHandler()
    try:
        if method == "GET":
            h.do_GET()
        else:
            h.do_POST()
    except Exception as e:
        body_out[0] = f"<h2>Erreur serveur : {e}</h2>".encode()
        status_code[0] = 500

    status_map = {200:"200 OK", 302:"302 Found", 303:"303 See Other",
                  403:"403 Forbidden", 404:"404 Not Found", 500:"500 Error"}
    status_str = status_map.get(status_code[0], str(status_code[0]))

    resp_headers = [("Content-Type", headers_out.get("Content-Type","text/html; charset=utf-8"))]
    if "Location"   in headers_out: resp_headers.append(("Location",   headers_out["Location"]))
    if "Set-Cookie" in headers_out: resp_headers.append(("Set-Cookie", headers_out["Set-Cookie"]))
    resp_headers.append(("Content-Length", str(len(body_out[0]))))

    start_response(status_str, resp_headers)
    return [body_out[0]]


# Initialiser la DB au démarrage (gunicorn l'importe comme module)
init_db()

if __name__ == "__main__":
    HOST = "0.0.0.0"
    PORT = int(os.environ.get("PORT", 8080))
    print(f"""
╔══════════════════════════════════════════════════╗
║       SENAT-DSI-ASSIST — Interventions réseau    ║
╠══════════════════════════════════════════════════╣
║  ✓ Base de données : {str(DB_PATH):<27}║
║  ✓ Serveur local  : http://localhost:{PORT}        ║
╚══════════════════════════════════════════════════╝
""")
    server = HTTPServer((HOST, PORT), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n⏹  Serveur arrêté.")

        print("\n⏹  Serveur arrêté.")
