#!/usr/bin/python3
"""Driver Radar — Linux CPU and GPU update monitor."""
import os, re, shlex, subprocess, sys, threading, tempfile, platform
from pathlib import Path
from datetime import datetime

def read(path):
    try:
        return Path(path).read_text(errors='replace').strip()
    except OSError:
        return ''

def run(*args, timeout=15, **env):
    return subprocess.run(args, capture_output=True, text=True, errors='replace',
        env=dict(os.environ, LC_ALL='C', **env), timeout=timeout)

import json
from urllib.request import Request,urlopen

VERSION='0.1.0-beta.3'
PROJECT='https://github.com/canek565/DriverRadar'

def version_key(tag):
    m=re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)(?:-(alpha|beta|rc)\.(\d+))?',tag)
    if not m: return ()
    return tuple(map(int,m.groups()[:3]))+(['alpha','beta','rc',None].index(m[4]),int(m[5] or 0))

def newest():
    req=Request('https://api.github.com/repos/canek565/DriverRadar/releases?per_page=50',
                headers={'User-Agent':'DriverRadar/'+VERSION})
    with urlopen(req,timeout=15) as reply:
        releases=json.load(reply)
    tags=[r['tag_name'] for r in releases if not r.get('draft') and version_key(r.get('tag_name',''))]
    if not tags: raise RuntimeError('Нет опубликованных версий')
    return max(tags,key=version_key)

import shutil

def download_program(tag):
    import ast
    if not version_key(tag) or version_key(tag)<=version_key(VERSION):
        raise ValueError('Нужна более новая версия.')
    src='https://raw.githubusercontent.com/canek565/DriverRadar/'+tag+'/DriverRadar.py'
    with urlopen(Request(src,headers={'User-Agent':'DriverRadar/'+VERSION}),timeout=25) as reply:
        if reply.geturl()!=src:
            raise ValueError('Неожиданный адрес файла.')
        data=reply.read(2_000_001)
    if len(data)>2_000_000:
        raise ValueError('Размер файла превышает лимит.')
    tree=ast.parse(data.decode('utf-8'))
    declared=[item.value.value for item in tree.body if isinstance(item,ast.Assign)
              and isinstance(item.value,ast.Constant)
              and any(isinstance(t,ast.Name) and t.id=='VERSION' for t in item.targets)]
    if declared!=[tag.removeprefix('v')]:
        raise ValueError('Версия файла не совпала с тегом GitHub.')
    compile(tree,'DriverRadar.py','exec')
    return data

def replace_program(path,data):
    if os.geteuid()==0:
        raise PermissionError('Запустите Driver Radar без sudo.')
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged=Path(tmp)/'DriverRadar.py'
        staged.write_bytes(data)
        staged.chmod(0o755)
        previous=Path(tmp)/'previous'
        shutil.copyfile(path,previous)
        previous.chmod(0o755)
        os.replace(previous,path.with_suffix('.py.bak'))
        os.replace(staged,path)



ARCH = Path('/etc/arch-release').exists() and shutil.which('pacman') is not None
if Path('/etc/pacman.conf').exists() and shutil.which('pacman') and not shutil.which('dpkg-query'):
    ARCH=True

def packagekit():
    import gi
    gi.require_version('PackageKitGlib','1.0')
    from gi.repository import PackageKitGlib as pk
    return pk,pk.Client.new()

def checked(result):
    error=result.get_error_code()
    if error:
        raise RuntimeError(error.get_details() or 'Ошибка PackageKit')
    return result.get_package_array()

def packages_local():
    if ARCH:
        q=run('pacman','-Q')
    elif shutil.which('dpkg-query'):
        q=run('dpkg-query','-W','-f='+'$'+'{db:Status-Abbrev} '+'$'+'{Package}:'+'$'+'{Architecture} '+'$'+'{Version}\\n')
        if q.returncode==0:
            return dict(x.split()[1:] for x in q.stdout.splitlines() if x[1:2]=='i' and len(x.split())==3)
    elif shutil.which('rpm'):
        q=run('rpm','-qa','--qf','%{NAME}:%{ARCH} %{VERSION}-%{RELEASE}\\n',timeout=40)
    else:
        return {}
    if q.returncode: raise RuntimeError('Не удалось прочитать список пакетов.')
    return dict(x.split(maxsplit=1) for x in q.stdout.splitlines())

def normal(name):
    name=name.split(':')[0].removeprefix('lib32-')
    if re.fullmatch(r'(?:libnvidia-(?:gl|compute|decode|encode|extra|fbc1)|nvidia-(?:utils|driver|dkms|kernel-common|kernel-source))-[0-9]+(?:-server)?(?:-open)?',name):
        return 'nvidia-utils'
    if name in ('nvidia-driver','nvidia-kernel-dkms','nvidia-dkms','nvidia-driver-libs',
                'akmod-nvidia','xorg-x11-drv-nvidia','xorg-x11-drv-nvidia-libs','libnvidia-glcore'):
        return 'nvidia-utils'
    if name in ('mesa-vulkan-drivers','mesa-dri-drivers','libgl1-mesa-dri','libglx-mesa0',
                'mesa-va-drivers','libegl-mesa0','Mesa-dri','Mesa-gallium'):
        return 'mesa'
    return {'intel-microcode':'intel-ucode','amd64-microcode':'amd-ucode',
            'microcode_ctl':'intel-ucode','firmware-amd-graphics':'linux-firmware-amdgpu',
            'intel-media-va-driver':'intel-media-driver','intel-media-va-driver-non-free':'intel-media-driver'}.get(name,name)

def modules(p):
    alias=read(p/'modalias')
    if not alias or not shutil.which('modprobe'): return 'Поиск модуля Linux недоступен'
    try:
        q=run('modprobe','--resolve-alias',alias)
        return 'Модули Linux по PCI ID — '+(', '.join(q.stdout.split()) or 'совпадений нет')
    except (OSError,subprocess.TimeoutExpired):
        return 'Не удалось проверить модули Linux'

def pk_plan(client,pk,ids):
    flags=1<<int(pk.TransactionFlagEnum.ONLY_TRUSTED)
    preview=checked(client.update_packages(flags | (1<<int(pk.TransactionFlagEnum.SIMULATE)),list(ids.values()),None,None))
    # Refuse unrelated packages, removals and unsupported simulation results.
    names=set()
    for pkg in preview:
        name=pkg.get_name()+':'+pkg.get_arch()
        if name not in ids or pkg.get_info()!=pk.InfoEnum.UPDATING or pkg.get_id().split(';')[:3]!=ids[name].split(';')[:3]:
            return False
        names.add(name)
    return names==set(ids)

def portable(allowed,notes):
    if not allowed:
        raise RuntimeError('Не найдены поддерживаемые пакеты драйверов для проверки.')
    try:
        pk,client=packagekit()
        client.set_cache_age(3600)
        candidates=checked(client.get_updates(0,None,None))
    except Exception as exc:
        raise RuntimeError('Проверка недоступна. Нужны PackageKit и его модуль для PyGObject. '+str(exc)) from exc
    changes,ids={},{}
    for pkg in candidates:
        key=pkg.get_name()+':'+pkg.get_arch()
        if key in allowed and pkg.get_info()!=pk.InfoEnum.BLOCKED:
            changes[key]=pkg.get_version()
            ids[key]=pkg.get_id()
    if ids:
        try:
            if pk_plan(client,pk,ids): return changes,ids
        except Exception:
            pass
        notes.append('PackageKit не подтвердил обновление только этих драйверов. Установка отключена.')
    return changes,{}

def inventory():
    packages = packages_local()
    cpu = dict(x.strip().split(':',1) for x in read('/proc/cpuinfo').split('\n\n')[0].splitlines() if ':' in x)
    cpu = {k.strip():v.strip() for k,v in cpu.items()}
    model = re.sub(r'^(\d+\w+ Gen )?|\(R\)|\(TM\)', '', cpu.get('model name','Процессор'))
    micro = read('/sys/devices/system/cpu/cpu0/microcode/version') or cpu.get('microcode','—')
    kernel = platform.release()
    base = read('/usr/lib/modules/'+kernel+'/pkgbase')
    if not base:
        base = 'linux'+re.sub(r'^[0-9.]+-\d+', '',kernel)
    kernels = {p.parent.name:read(p) for p in Path('/usr/lib/modules').glob('*/pkgbase')}
    pending = kernel not in kernels and base in kernels.values()
    names = {}
    try:
        for line in run('lspci','-Dmm').stdout.splitlines():
            addr,kind,vendor,name,*_ = shlex.split(line)
            names[addr] = name
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    cards = []
    def add(priority, title, info, wanted):
        data = {p:packages[p] for p in sorted(packages) if wanted(normal(p))}
        cards.append((priority,title,info,data))
    for p in sorted(Path('/sys/bus/pci/devices').glob('*')):
        if not read(p/'class').startswith('0x03'):
            continue
        vendor = read(p/'vendor')
        driver = (p/'driver').resolve().name if (p/'driver').exists() else 'не привязан'
        ver = read(p/'driver/module/version')
        info = 'Драйвер  '+driver+' '+ver
        if driver=='не привязан':
            info+=' · '+vendor[2:]+':'+read(p/'device')[2:]+' · '+modules(p)
        name = names.get(p.name,read(p/'device'))
        match = re.search(r'\[([^]]+)\]', name)
        if match:
            name = match[1]
        if vendor == '0x10de':
            add(0,'NVIDIA '+name, info, lambda x: x in ('nvidia','nvidia-dkms','nvidia-open','nvidia-open-dkms','nvidia-utils','opencl-nvidia','linux-firmware-nvidia','libva-nvidia-driver',base+'-nvidia',base+'-nvidia-open') or (driver=='nouveau' and x in ('mesa','vulkan-nouveau')))
        elif vendor in ('0x8086','0x1002'):
            intel = vendor=='0x8086'
            family = 'intel' if intel else 'radeon'
            add(2 if intel else 0, ('Intel ' if intel else 'AMD ')+name, info+'  ·  ядро '+kernel,
                lambda x: x in ('mesa','vulkan-'+family,'libva-mesa-driver','mesa-vdpau') or x.startswith(('intel-media-driver','linux-firmware-intel') if intel else ('linux-firmware-amdgpu','linux-firmware-radeon','amdvlk')))
        else:
            add(2,name,info,lambda x:False)
    ucode = {'GenuineIntel':'intel-ucode','AuthenticAMD':'amd-ucode'}.get(cpu.get('vendor_id'))
    add(1,model,'Микрокод  '+micro+'  ·  ядро '+kernel, lambda x: x==ucode)
    notes = []
    if ARCH and pending:
        notes.append('Запущено ядро '+kernel+', установлено '+packages.get(base,'другое')+'. Для перехода на новое ядро нужна перезагрузка.')
    if ARCH and ucode and ucode not in packages:
        notes.append('Отдельный пакет '+ucode+' не найден.')
    if len(cards)==1:
        notes.append('Видеокарты PCI не обнаружены.')
    return sorted(cards,key=lambda c:c[0]),notes

NOTICE='Только драйверы, прошивки GPU и микрокод CPU. Ядро и другие пакеты исключены.'

def plan(db,targets):
    if not targets:
        return {},''
    q=run('/usr/bin/pacman','-Sp','--needed','--noconfirm','--dbpath',db,
          '--print-format','%n %v %l','--',*sorted(targets))
    if q.returncode:
        return {},'Не удалось согласовать зависимости.'
    urls={}
    extra=[]
    for line in q.stdout.splitlines():
        name,version,url=line.split(maxsplit=2)
        if name not in targets:
            extra.append(name+' '+version)
        elif version==targets[name] and url.startswith('https://') and url.split('/')[-1].startswith(name+'-'):
            urls[name]=url
    if extra:
        return {},'Требуется также '+', '.join(extra)+'.'
    if urls.keys()!=targets.keys():
        return {},'Не удалось подтвердить версии и адреса пакетов.'
    return urls,''

def select(db,updates,notes):
    if not updates: return {}
    policy=run('pacman-conf','RemoteFileSigLevel')
    if not policy.stdout.strip(): policy=run('pacman-conf','SigLevel')
    if policy.returncode or {x for x in policy.stdout.split() if x.startswith('Package')}!={'PackageRequired','PackageTrustedOnly'}:
        notes.append('Для установки требуется обязательная проверка подписей пакетов.')
        return {}
    selected={}
    groups={}
    for name,version in updates.items():
        key='NVIDIA' if 'nvidia' in name else ('Микрокод' if name.endswith('-ucode') else 'Графика')
        groups.setdefault(key,{})[name]=version
    for key,group in groups.items():
        urls,why=plan(db,group)
        if why: notes.append(key+' — установка пропущена. '+why)
        selected.update(urls)
    if len(groups)>1 and selected:
        selected,why=plan(db,{n:updates[n] for n in selected})
        if why: notes.append(why)
    return selected

def online(cards,notes):
    allowed={p for _,_,_,data in cards for p in data}
    if not ARCH: return portable(allowed,notes)
    with tempfile.TemporaryDirectory(prefix='driver-radar-') as db:
        result = run('checkupdates','--nocolor',timeout=120,CHECKUPDATES_DB=db)
        if result.returncode == 2:
            return {},{}
        if result.returncode:
            raise RuntimeError('Нет данных из репозиториев. Проверьте сеть и зеркала pacman.')
        updates = {}
        for row in result.stdout.splitlines():
            fields = row.split()
            if len(fields)>=4 and fields[2]=='->':
                updates[fields[0]]=fields[3]
        if not updates:
            raise RuntimeError('Не удалось прочитать ответ checkupdates.')
        updates={p:v for p,v in updates.items() if p in allowed}
        return updates,select(db,updates,notes)

def scan():
    cards,notes = inventory()
    urls={}
    try:
        changes,urls = online(cards,notes)
    except FileNotFoundError:
        changes = None
        notes.append('Для проверки нужен checkupdates из pacman-contrib.')
    except (RuntimeError,subprocess.TimeoutExpired,OSError) as e:
        changes = None
        notes.append(str(e) if isinstance(e,RuntimeError) else 'Проверка недоступна. Повторите позднее.')
    return cards,notes,changes,urls

def describe(cards,notes,changes):
    found = {p for _,_,_,data in cards for p in data if p in (changes or {})}
    status = 'Обновления не проверены' if changes is None else ('Найдено обновлений — '+str(len(found)) if found else 'Новых версий пакетов нет')
    rows=[]
    for priority,name,info,data in cards:
        lines = [(p,v, (changes or {}).get(p)) for p,v in data.items()]
        lines.sort(key=lambda x:x[2] is None)
        rows.append((priority,name,info,lines))
    return status,rows

def report(status,rows,notes):
    out = ['Driver Radar  •  '+datetime.now().strftime('%d.%m.%Y %H:%M'), status,*notes]
    for _,name,info,lines in rows:
        out += ['',name,info]+[p+'  '+v+(' → '+new if new else '') for p,v,new in lines]
    return '\n'.join(out)

if __name__=='__main__' and '--check' in sys.argv:
    cards,notes,changes,urls=scan()
    print(report(*describe(cards,notes,changes),notes))
    sys.exit(int(changes is None))

import gi
gi.require_version('Gtk','4.0')
from gi.repository import Gtk,Gdk,GLib

CSS = b"""
window {background:#10151c;color:#edf3fa;font-family:Inter, Cantarell, sans-serif;font-size:15px;}
.head {font-size:26px;font-weight:800;}
.title {font-size:19px;font-weight:700;}
.muted {color:#adbdcf;font-size:14px;}
.green {color:#62e4bd;font-weight:700;}
.warn {color:#ffcc80;}
.panel {background:#1a2330;border:1px solid #313f50;border-radius:16px;padding:17px;}
.tag {background:#203d3a;color:#84f5cd;border-radius:8px;padding:6px 10px;font-weight:700;}
button {background:#263448;color:#edf3fa;border:0;box-shadow:none;text-shadow:none;padding:10px 16px;border-radius:10px;font-weight:bold;}
button:hover {background:#354862;}
button.go {background:#64e4bc;color:#102620;}
button.go:hover {background:#92f2d3;}
button:disabled {opacity:.55;}
expander title {color:#b3c8e0;padding:4px 0;}
"""
def box(horizontal=False,gap=9):
    return Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL if horizontal else Gtk.Orientation.VERTICAL,spacing=gap)
def label(s,style='',grow=False):
    w=Gtk.Label(label=s,xalign=0,wrap=True,hexpand=grow,selectable=True)
    if style: w.add_css_class(style)
    return w

class Radar:
    def __init__(self,app):
        self.win=Gtk.ApplicationWindow(application=app,title='Driver Radar')
        self.win.set_default_size(800,760)
        css=Gtk.CssProvider()
        if hasattr(css,'load_from_string'): css.load_from_string(CSS.decode())
        else: css.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(),css,800)
        outer=box(gap=16)
        for side in ['top','bottom','start','end']:
            getattr(outer,'set_margin_'+side)(22)
        self.win.set_child(outer)
        bar=box(True,14)
        self.win.set_icon_name('DriverRadar')
        icon=Gtk.Image.new_from_file(str(Path(__file__).with_suffix('.svg')))
        icon.set_pixel_size(42)
        icon.add_css_class('green')
        bar.append(icon)
        bar.append(label('Driver Radar','head',True))
        self.spin=Gtk.Spinner()
        bar.append(self.spin)
        self.go=Gtk.Button(label='Проверить драйверы')
        self.installing=False
        self.upgrading=False
        self.next_tag=None
        self.urls={}
        self.win.connect('close-request',lambda *_: self.installing or self.upgrading)
        self.go.connect('clicked',self.start)
        bar.append(self.go)
        settings=Gtk.MenuButton(label='Настройки')
        pop=Gtk.Popover()
        settings.set_popover(pop)
        options=box()
        options.set_size_request(295,-1)
        options.append(label('Driver Radar  '+VERSION,'title'))
        self.version_status=label('Версия приложения проверяется отдельно от драйверов.','muted')
        self.version_status.set_max_width_chars(32)
        options.append(self.version_status)
        self.check_app=Gtk.Button(label='Проверить обновления приложения')
        self.check_app.connect('clicked',self.check_version)
        options.append(self.check_app)
        self.apply_app=Gtk.Button(label='Установить обновление')
        self.apply_app.add_css_class('go')
        self.apply_app.connect('clicked',self.upgrade_app)
        self.apply_app.set_visible(False)
        options.append(self.apply_app)
        self.release=Gtk.LinkButton.new_with_label(PROJECT+'/releases','Открыть выпуски GitHub')
        options.append(self.release)
        pop.set_child(options)
        bar.append(settings)
        outer.append(bar)
        self.offer=box(True,10)
        self.offer.add_css_class('panel')
        self.offer_text=label('','green',True)
        self.offer.append(self.offer_text)
        self.later=Gtk.Button(label='Позже')
        self.later.connect('clicked',lambda _: self.offer.set_visible(False))
        self.offer.append(self.later)
        self.accept=Gtk.Button(label='Обновить')
        self.accept.add_css_class('go')
        self.accept.connect('clicked',lambda _: self.upgrade_app(self.apply_app))
        self.apply_app.bind_property('sensitive',self.accept,'sensitive',0)
        self.offer.append(self.accept)
        self.offer.set_visible(False)
        outer.append(self.offer)
        self.status=label('','title')
        outer.append(self.status)
        self.scroll=Gtk.ScrolledWindow(vexpand=True)
        self.scroll.set_policy(Gtk.PolicyType.NEVER,Gtk.PolicyType.AUTOMATIC)
        outer.append(self.scroll)
        footer=box(True)
        self.result=label('','warn')
        self.result.set_visible(False)
        outer.append(self.result)
        self.preview=Gtk.Expander(label='Пакеты драйверов')
        self.preview.set_visible(False)
        view=Gtk.ScrolledWindow()
        view.set_size_request(-1,115)
        self.packages=label('','muted')
        view.set_child(self.packages)
        self.preview.set_child(view)
        outer.append(self.preview)
        self.notice=label(NOTICE,'muted')
        outer.append(self.notice)
        self.update=Gtk.Button(label='Обновить драйверы')
        self.update.add_css_class('go')
        self.update.connect('clicked',self.install)
        footer.append(self.update)
        footer.append(box())
        footer.get_last_child().set_hexpand(True)
        self.copy=Gtk.Button(label='Скопировать отчёт')
        self.copy.connect('clicked',self.copy_text)
        footer.append(self.copy)
        outer.append(footer)
        self.win.present()
        self.start()
        self.check_version(self.check_app)

    def upgrade_app(self,button):
        if self.installing or self.upgrading or not self.next_tag: return
        tag=self.next_tag
        self.upgrading=True
        self.offer.set_visible(True)
        self.offer_text.set_text('Загружаю Driver Radar '+tag+'…')
        self.later.set_visible(False)
        self.accept.set_visible(False)
        button.set_sensitive(False)
        self.check_app.set_sensitive(False)
        self.update.set_sensitive(False)
        self.version_status.set_text('Загружаю '+tag+' из canek565/DriverRadar…')
        def done(error):
            self.upgrading=False
            self.update.set_sensitive(bool(self.urls) and self.go.get_sensitive())
            if error:
                self.offer_text.set_text('Не удалось обновить Driver Radar. Подробности в настройках.')
                self.later.set_visible(True)
                self.accept.set_visible(True)
                self.version_status.set_text('Обновление не установлено. '+error)
                self.check_app.set_sensitive(True)
                button.set_sensitive(True)
            else:
                self.next_tag=None
                self.offer_text.set_text('Установлена '+tag+'. Перезапустите Driver Radar.')
                self.later.set_label('Закрыть')
                self.later.set_visible(True)
                self.version_status.set_text('Установлена '+tag+'. Закройте и откройте Driver Radar заново.')
                button.set_visible(False)
            return False
        def worker():
            try:
                data=download_program(tag)
                replace_program(Path(__file__).resolve(),data)
            except Exception as e:
                GLib.idle_add(done,str(e))
            else:
                GLib.idle_add(done,None)
        threading.Thread(target=worker,daemon=True).start()

    def check_version(self,button):
        self.offer.set_visible(False)
        self.release.set_uri(PROJECT+'/releases')
        self.release.set_label('Открыть выпуски GitHub')
        button.set_sensitive(False)
        self.apply_app.set_visible(False)
        self.next_tag=None
        self.version_status.set_text('Проверяю GitHub…')
        def done(tag):
            button.set_sensitive(True)
            if not tag:
                self.version_status.set_text('Нет ответа GitHub. Повторите позже.')
            elif version_key(tag)>version_key(VERSION):
                self.next_tag=tag
                self.offer_text.set_text('Доступна новая версия Driver Radar '+tag+'. Обновить приложение?')
                self.offer.set_visible(True)
                self.version_status.set_text('Доступна '+tag+' из canek565/DriverRadar. Текущая версия сохранится в DriverRadar.py.bak.')
                self.apply_app.set_label('Установить '+tag)
                self.apply_app.set_visible(True)
                self.apply_app.set_sensitive(not self.installing)
                self.release.set_uri(PROJECT+'/releases/tag/'+tag)
                self.release.set_label('Описание '+tag+' на GitHub')
            else:
                self.version_status.set_text('Установлена актуальная версия.')
            return False
        def check():
            try: tag=newest()
            except Exception: tag=None
            GLib.idle_add(done,tag)
        threading.Thread(target=check,daemon=True).start()

    def copy_text(self,b):
        self.win.get_clipboard().set(self.text)
        b.set_label('Скопировано')
    def install(self,*args):
        if self.installing or not self.update.get_sensitive():
            return
        self.installing=True
        self.apply_app.set_sensitive(False)
        self.go.set_sensitive(False)
        self.update.set_sensitive(False)
        self.copy.set_sensitive(False)
        self.preview.set_visible(False)
        self.result.set_visible(False)
        self.spin.start()
        self.status.set_text('Обновление драйверов · ожидаю авторизацию…')
        self.notice.set_text('Дождитесь завершения обновления. Не выключайте компьютер.')
        log=Gtk.TextView(editable=False,monospace=True,wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self.scroll.set_child(log)
        self.log=log
        threading.Thread(target=self.run_install,daemon=True).start()

    def output(self,line):
        self.status.set_text('Обновление драйверов…')
        buf=self.log.get_buffer()
        buf.insert(buf.get_end_iter(),line)
        self.log.scroll_to_iter(buf.get_end_iter(),0,False,0,0)
        return False

    def run_install(self):
        try:
            cards,notes,changes,urls=scan()
            if not urls or urls!=self.urls:
                GLib.idle_add(self.output,'Список пакетов изменился или недоступен. '+ ' '.join(notes))
                GLib.idle_add(self.finished,1)
                return
            if not ARCH:
                pk,client=packagekit()
                client.set_interactive(True)
                if not pk_plan(client,pk,urls):
                    raise RuntimeError('Состав обновления изменился.')
                GLib.idle_add(self.output,'PackageKit — установка драйверов…')
                checked(client.update_packages(1<<int(pk.TransactionFlagEnum.ONLY_TRUSTED),list(urls.values()),None,None))
                GLib.idle_add(self.finished,0)
                return
            with subprocess.Popen(['/usr/bin/pkexec','--disable-internal-agent',
                    '/usr/bin/pacman','-U','--needed','--ignore','*','--noconfirm',
                    '--color','never','--',*urls.values()],
                    stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,text=True,errors='replace') as proc:
                for line in proc.stdout:
                    GLib.idle_add(self.output,line)
                code=proc.wait()
        except Exception as e:
            GLib.idle_add(self.output,str(e))
            code=1
        GLib.idle_add(self.finished,code)

    def finished(self,code):
        self.installing=False
        self.apply_app.set_sensitive(True)
        self.spin.stop()
        self.result.set_visible(True)
        self.notice.set_text(NOTICE)
        if code==0:
            self.result.set_text('Обновление завершено. Перезагрузите компьютер для применения изменений.')
            self.start()
        else:
            self.go.set_sensitive(True)
            self.status.set_text({126:'Авторизация отменена',127:'Нет разрешения на обновление'}.get(code,'Обновление не завершено'))
            self.result.set_text('Для повторной попытки нажмите «Проверить обновления».')
            buf=self.log.get_buffer()
            self.text=self.status.get_text()+'\n'+buf.get_text(*buf.get_bounds(),False)
            self.copy.set_sensitive(True)
        return False

    def start(self,*args):
        if self.installing: return
        if args: self.result.set_visible(False)
        self.update.set_sensitive(False)
        self.preview.set_visible(False)
        self.preview.set_expanded(False)
        self.go.set_sensitive(False)
        self.copy.set_sensitive(False)
        self.copy.set_label('Скопировать отчёт')
        self.spin.start()
        self.status.set_text('Проверяю оборудование и репозитории…')
        self.scroll.set_child(None)
        def worker():
            try: result=scan()
            except Exception as e: result=([],['Ошибка сканирования — '+str(e)],None,{})
            GLib.idle_add(self.show,*result)
        threading.Thread(target=worker,daemon=True).start()
    def show(self,cards,notes,changes,urls):
        self.urls=urls
        self.spin.stop()
        self.go.set_sensitive(True)
        self.copy.set_sensitive(True)
        status,rows=describe(cards,notes,changes)
        self.text=report(status,rows,notes)
        self.status.set_text(status+'   ·   '+datetime.now().strftime('%H:%M'))
        content=box(gap=12)
        self.scroll.set_child(content)
        for note in notes: content.append(label(note,'warn'))
        for priority,name,info,lines in rows:
            panel=box()
            panel.add_css_class('panel')
            top=box(True)
            title=box(gap=4)
            title.set_hexpand(True)
            title.append(label('ПРОЦЕССОР' if priority==1 else 'ВИДЕОКАРТА','green'))
            title.append(label(name,'title'))
            top.append(title)
            count=sum(bool(n) for p,v,n in lines)
            badge=label('Обновлений  '+str(count) if count else ('Нет данных' if changes is None or not lines else 'Актуально'),'tag' if count else 'muted')
            badge.set_valign(Gtk.Align.CENTER)
            top.append(badge)
            panel.append(top)
            panel.append(label(info,'muted'))
            rest=box()
            for p,v,new in lines:
                line=box(True)
                line.append(label(p,'',True))
                line.append(label(v+('  →  '+new if new else ''),'green' if new else 'muted'))
                (panel if new else rest).append(line)
            if rest.get_first_child():
                more=Gtk.Expander(label='Остальные пакеты' if count else 'Установленные пакеты')
                more.set_child(rest)
                panel.append(more)
            content.append(panel)
        if ARCH: content.append(label('Частичные обновления в Arch Linux и производных могут вызвать несовместимость. Пакеты с дополнительными зависимостями пропускаются.','muted'))
        available=bool(urls)
        self.update.set_sensitive(available and not self.upgrading)
        if available:
            self.preview.set_label(f'Будет установлено пакетов — {len(urls)}')
            self.packages.set_text('\n'.join(f'{p}  →  {v}' for p,v in sorted(changes.items()) if p in urls))
            self.preview.set_visible(True)
        return False

if __name__=='__main__':
    GLib.set_prgname('DriverRadar')
    GLib.set_application_name('Driver Radar')
    app=Gtk.Application(application_id='io.local.DriverRadar')
    def activate(a):
        if a.get_active_window(): a.get_active_window().present()
        else: a.radar=Radar(a)
    app.connect('activate',activate)
    app.run(None)
