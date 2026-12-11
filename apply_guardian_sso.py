"""Add EnRoute's optional web sign-in integration without replacing unrelated website code."""
from pathlib import Path
import argparse

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('root',nargs='?',default='.',help='Guardian website source directory');args=parser.parse_args()
    root=Path(args.root).resolve();source=Path(__file__).resolve().with_name('enroute_sso.py')
    hooks=[('main.py','import application_auth\n','import application_auth\nimport enroute_sso\n'),('account_security.py',"    session['customer_session'] = raw\n\n    return redirect(\n        url_for('accounts.dashboard')\n    )", "    session['customer_session'] = raw\n\n    from enroute_sso import continue_after_login\n    continuation = continue_after_login()\n    if continuation is not None:\n        return continuation\n\n    return redirect(\n        url_for('accounts.dashboard')\n    )")]
    changes=[]
    for name,old,new in hooks:
        path=root/name
        if not path.is_file():raise SystemExit(f'Missing {name}; select the Guardian website repository root.')
        text=path.read_text(encoding='utf-8')
        if new in text:continue
        if text.count(old)!=1:raise SystemExit(f'{name}: source hook not recognized; no files changed. Review manually.')
        updated=text.replace(old,new,1);compile(updated,str(path),'exec');changes.append((path,updated))
    module=source.read_text(encoding='utf-8');compile(module,str(source),'exec');dest=root/'enroute_sso.py'
    if dest.exists() and dest.read_text(encoding='utf-8')!=module:raise SystemExit('An alternate enroute_sso.py already exists; review manually. No files changed.')
    if not dest.exists():changes.append((dest,module))
    for path,updated in changes:path.write_text(updated,encoding='utf-8');print('Updated',path.name)
    print('Guardian EnRoute integration applied. Review git diff before deployment. No database migrations required.')

if __name__=='__main__':main()
