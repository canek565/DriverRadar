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

VERSION='0.1.0-beta.6'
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

import math
import time
try:
    gi.require_foreign('cairo')
    HAS_CAIRO=True
except ImportError:
    HAS_CAIRO=False

CONFIG=Path(GLib.get_user_config_dir())/'DriverRadar'/'appearance.json'
THEMES={
    'Север': '0b121b 141f2c 203244 293d50 f0f6ff aec1d5 64ebcf 062923 153b3d ffc67d 392d24',
    'Ирис': '151222 211d35 342d51 463b65 faf6ff c1b8db c2a6ff 24123f 382957 ffce88 463024',
    'Океан': '051628 0b2540 133858 225078 f1f9ff a6c9e6 76caff 062039 113f60 fdd088 403125',
    'Снег': 'eff4f8 ffffff e4edf4 cfdde7 12263b 475e74 006b60 ffffff d9f5ec 904508 ffead1',
    'Графит': '090a0c 151619 26282e 373a41 f7f8fa c3c7ce e3e7ed 14161a 292d34 ffcc83 402f20',
    'Тайга': '091711 10261e 1c392d 2a493c effcf2 b4d6c4 91ed97 102917 1a402a ffd587 3d3223',
    'Янтарь': '19140e 271f16 3c3020 51432d fff5df decbb0 ffc354 301b00 453116 ffb3a2 492529',
    'Вишня': '1a0c14 2b1420 41202d 5a3041 fff1f5 e5bfcb ff91a9 380b1b 4d1c31 ffd38a 433125',
    'Неон': '080a17 13152a 202443 34365a f5f6ff c0c7f5 d1ff56 152600 273619 ffbca2 462832',
    'Закат': '1c1026 2d1a38 41294f 563664 fff4ff e6c9ea ffaf7c 32142a 4e2a36 ffe192 42321b',
    'Лаванда': 'f1eefa fefcff eae4f7 d8cfee 271c45 544568 593298 ffffff ece3ff 813d04 ffebca',
    'Мята': 'e9f6ef fbfffc dcefe5 c2dfd2 102e26 385b50 005b43 ffffff d4f3e4 843d10 ffead8',
    'Персик': 'fff1e8 fffbf8 fae6d9 edd1c1 3a2119 704939 943319 ffffff ffdfcc 793b08 ffeacc',
    'Сакура': 'fff0f4 fffbfd fae3eb edcbd9 3f1b30 70455b 922052 ffffff ffdfea 784013 ffead8',
    'Лёд': 'eaf4ff fcfeff dfeefa c6dbef 102843 365576 124e98 ffffff dcebff 773b08 ffecd3',
    'Бумага': 'f5f1e6 fffdf6 ece7d8 ddd6c1 302b20 564e3f 59451e ffffff f1e6c8 823812 fce4ce'
}

def theme_factory():
    factory=Gtk.SignalListItemFactory()
    def setup(_,item):
        row=Gtk.Box(spacing=9)
        row.append(Gtk.Label(xalign=0,hexpand=True))
        sample=Gtk.Label()
        sample.set_can_target(False)
        row.append(sample)
        item.set_child(row)
    def bind(_,item):
        name=item.get_item().get_string()
        row=item.get_child()
        row.get_first_child().set_text(name)
        colors=THEMES[name].split()
        row.get_last_child().set_markup(''.join(
            f'<span foreground="#{colors[i]}">●</span>' for i in (0,3,6)))
    factory.connect('setup',setup)
    factory.connect('bind',bind)
    return factory

def preferences():
    try:
        saved=json.loads(CONFIG.read_text())
        return list(THEMES).index(saved['theme']),saved.get('motion') is not False
    except (ValueError,KeyError,TypeError,OSError):
        return 0,True

def stylesheet(index,motion):
    bg,card,soft,edge,fg,sub,accent,ink,tint,warn,amber=['#'+v for v in list(THEMES.values())[index].split()]
    return f"""
    window, popover contents, listview {{background:{bg};color:{fg};font-family:Inter,Cantarell,sans-serif;font-size:15px;}}
    popover contents {{padding:15px;border:1px solid {edge};border-radius:18px;}}
    label {{color:{fg};}}
    button label,button.details label,button.go label,button:disabled label,row:selected label {{color:inherit;}}
    textview,textview text {{background:{card};color:{fg};}}
    selection {{background:{accent};color:{ink};}}
    .head {{font-size:25px;font-weight:800;letter-spacing:-0.6px;}}
    .title {{font-size:18px;font-weight:700;}}
    .muted,expander title {{color:{sub};font-size:14px;}}
    .green,spinner,button.link label {{color:{accent};font-weight:700;}}
    .warn {{color:{warn};}}
    .panel,.summary {{background:{card};border:1px solid {edge};border-radius:18px;padding:14px 18px;}}
    .panel:hover {{border-color:{accent};}}
    .summary {{background-image:linear-gradient(110deg,{tint},{card});padding:8px 16px;}}
    .tag,.blocked,.tile {{background:{tint};color:{accent};border-radius:10px;padding:6px 11px;font-size:13px;font-weight:700;}}
    .blocked {{background:{amber};color:{warn};}}
    .tile {{padding:11px;border-radius:13px;}}
    button {{background:{soft};color:{fg};border:0;box-shadow:none;text-shadow:none;padding:10px 15px;border-radius:11px;font-weight:bold;}}
    button:hover {{background:{edge};}}
    button.go,switch:checked,row:selected {{background:{accent};color:{ink};}}
    button.go:hover {{background:shade({accent},{0.9 if ink=="#ffffff" else 1.1});}}
    button:disabled {{background:{soft};color:{sub};opacity:1;}}
    button.details {{background:transparent;color:{sub};padding:2px 0;font-size:13px;}}
    button.details:hover {{color:{accent};}}
    button:active {{box-shadow:inset 0 0 0 2px {sub};}}
    .panel,button,.summary,window {{transition:background-color {220 if motion else 0}ms ease,border-color {180 if motion else 0}ms ease;}}
    separator {{background:{edge};}}
    scrollbar slider {{min-width:10px;min-height:10px;background:{edge};}}
    """

def instrument(kind):
    if not HAS_CAIRO:
        img=Gtk.Image.new_from_icon_name('computer-symbolic')
        img.add_css_class('tile')
        return img
    area=Gtk.DrawingArea(content_width=28,content_height=28,valign=Gtk.Align.CENTER)
    area.add_css_class('tile')
    def draw(w,c,width,height):
        color=w.get_style_context().get_color()
        c.set_source_rgb(color.red,color.green,color.blue)
        c.set_line_width(1.8)
        if kind==1:
            c.rectangle(5,5,18,18)
            c.rectangle(10,10,8,8)
            for i in (8,14,20):
                for a,b in ((1,5),(23,27)):
                    c.move_to(i,a);c.line_to(i,b)
                    c.move_to(a,i);c.line_to(b,i)
        else:
            c.rectangle(2,6,24,15)
            c.move_to(5,24);c.line_to(16,24)
            for x in (9,19):
                c.new_sub_path();c.arc(x,13.5,3.6,0,math.tau)
        c.stroke()
    area.set_draw_func(draw)
    return area

def box(horizontal=False,gap=9):
    return Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL if horizontal else Gtk.Orientation.VERTICAL,spacing=gap)
def label(s,style='',grow=False):
    w=Gtk.Label(label=s,xalign=0,wrap=True,hexpand=grow,selectable=style not in ("head","title","tag","blocked"))
    if style: w.add_css_class(style)
    return w

class Radar:
    def __init__(self,app):
        self.win=Gtk.ApplicationWindow(application=app,title='Driver Radar')
        self.win.set_default_size(880,800)
        self.css=Gtk.CssProvider()
        self.revealers=[]
        self.tick=None
        theme,motion=preferences()
        self.theme=Gtk.DropDown.new_from_strings(list(THEMES))
        self.theme.set_factory(theme_factory())
        self.theme.set_list_factory(theme_factory())
        self.theme.set_size_request(184,-1)
        self.theme.set_selected(theme)
        self.motion=Gtk.Switch(active=motion,valign=Gtk.Align.CENTER)
        self.set_style()
        self.theme.connect('notify::selected',self.set_style)
        self.motion.connect('notify::active',self.set_style)
        display=Gdk.Display.get_default()
        Gtk.StyleContext.add_provider_for_display(display,self.css,800)
        self.win.connect('destroy',lambda *_: Gtk.StyleContext.remove_provider_for_display(display,self.css))
        outer=box(gap=12)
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
        self.spin.connect("notify::spinning",lambda *_:self.radar_motion())
        self.go=Gtk.Button(label='Проверить драйверы')
        self.installing=False
        self.upgrading=False
        self.scanning=False
        self.restart_tag=None
        self.next_tag=None
        self.urls={}
        self.win.connect('close-request',lambda *_: self.installing or self.upgrading)
        self.go.connect('clicked',self.start)
        self.go.add_css_class('go')
        self.go.set_valign(Gtk.Align.CENTER)
        settings=Gtk.MenuButton(label='Настройки')
        pop=Gtk.Popover()
        settings.set_popover(pop)
        options=box()
        options.set_size_request(295,-1)
        options.append(label('Оформление','title'))
        for name,control in [('Тема',self.theme),('Анимации',self.motion)]:
            row=box(True)
            row.append(label(name,'',True))
            row.append(control)
            options.append(row)
        options.append(Gtk.Separator())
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
        summary=box(True,16)
        summary.add_css_class('summary')
        self.dial=Gtk.DrawingArea(content_width=82,content_height=82)
        self.dial.add_css_class('green')
        if HAS_CAIRO:
            self.dial.set_draw_func(self.draw_radar)
            summary.append(self.dial)
        else:
            summary.append(self.spin)
        stats=box(gap=4)
        stats.set_valign(Gtk.Align.CENTER)
        stats.set_hexpand(True)
        stats.append(self.status)
        self.meta=label('','muted')
        stats.append(self.meta)
        summary.append(stats)
        summary.append(self.go)
        outer.append(summary)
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
        self.win.set_focus(self.go)
        self.win.present()
        self.start()
        self.check_version(self.check_app)

    def set_style(self,*args):
        index=self.theme.get_selected()
        enabled=self.motion.get_active()
        self.animate=enabled and Gtk.Settings.get_default().get_property('gtk-enable-animations')
        style=stylesheet(index,self.animate)
        if hasattr(self.css,'load_from_string'): self.css.load_from_string(style)
        else: self.css.load_from_data(style.encode())
        for rev in self.revealers:
            rev.set_transition_duration(280 if self.animate else 0)
        if args:
            try:
                CONFIG.parent.mkdir(parents=True,exist_ok=True)
                with tempfile.NamedTemporaryFile('w',dir=CONFIG.parent,delete=False) as f:
                    json.dump(dict(theme=list(THEMES)[index],motion=enabled),f)
                os.replace(f.name,CONFIG)
            except OSError:
                self.result.set_text('Не удалось сохранить оформление.')
                self.result.set_visible(True)
        if hasattr(self,'dial'): self.radar_motion()

    def radar_motion(self):
        if not HAS_CAIRO: return
        if self.tick:
            self.dial.remove_tick_callback(self.tick)
            self.tick=None
        self.dial.queue_draw()
        if self.animate and self.spin.get_spinning():
            def pulse(widget,clock):
                widget.queue_draw()
                return True
            self.tick=self.dial.add_tick_callback(pulse)

    def draw_radar(self,w,c,width,height):
        color=w.get_style_context().get_color()
        def paint(alpha):
            c.set_source_rgba(color.red,color.green,color.blue,alpha)
        c.translate(width/2,height/2)
        c.scale(min(width,height)/82,min(width,height)/82)
        c.set_line_width(1.3)
        for radius in (12,23,34):
            paint(0.48 if radius==34 else 0.27)
            c.arc(0,0,radius,0,math.tau);c.stroke()
        paint(.23)
        c.move_to(-37,0);c.line_to(37,0)
        c.move_to(0,-37);c.line_to(0,37);c.stroke()
        angle=time.monotonic()*3.8 if self.tick else -0.8
        for i in range(36):
            paint(.46*(1-i/36))
            c.move_to(0,0);c.arc(0,0,33,angle-(i+1)*.04,angle-i*.04+.015);c.fill()
        paint(1)
        c.set_line_width(2)
        c.move_to(0,0);c.line_to(34*math.cos(angle),34*math.sin(angle));c.stroke()
        for x,y in ((0,0),(17,-15),(-19,6),(9,15)):
            paint(.19);c.arc(x,y,6,0,math.tau);c.fill()
            paint(1);c.arc(x,y,3,0,math.tau);c.fill()

    def reveal(self,child,transition):
        rev=Gtk.Revealer(transition_type=transition,transition_duration=280 if self.animate else 0)
        rev.set_child(child)
        self.revealers.append(rev)
        return rev

    def schedule_restart(self):
        if self.scanning:
            self.offer_text.set_text('Обновление установлено. Перезапуск после проверки драйверов…')
            return
        tag=self.restart_tag
        self.restart_tag=None
        self.go.set_sensitive(False)
        message='Установлена '+tag+'. Перезапускаю Driver Radar…'
        self.offer_text.set_text(message)
        self.version_status.set_text(message)
        def restart():
            try:
                os.execv(sys.executable,[sys.executable,str(Path(__file__).resolve())])
            except OSError as exc:
                self.upgrading=False
                self.go.set_sensitive(True)
                self.update.set_sensitive(bool(self.urls))
                self.offer_text.set_text('Обновление установлено. Откройте Driver Radar заново вручную.')
                self.version_status.set_text('Не удалось перезапустить приложение. '+str(exc))
                self.later.set_label('Закрыть')
                self.later.set_visible(True)
            return False
        GLib.timeout_add(450,restart)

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
            if error is not None:
                self.upgrading=False
                self.update.set_sensitive(bool(self.urls) and self.go.get_sensitive())
                self.offer_text.set_text('Не удалось обновить Driver Radar. Подробности в настройках.')
                self.later.set_visible(True)
                self.accept.set_visible(True)
                self.version_status.set_text('Обновление не установлено. '+error)
                self.check_app.set_sensitive(True)
                button.set_sensitive(True)
            else:
                self.next_tag=None
                button.set_visible(False)
                self.restart_tag=tag
                self.schedule_restart()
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
                self.offer_text.set_text('Доступна новая версия Driver Radar '+tag+'. Обновить и перезапустить?')
                self.offer.set_visible(True)
                self.version_status.set_text('Доступна '+tag+' из canek565/DriverRadar. После установки приложение перезапустится. Копия сохранится в DriverRadar.py.bak.')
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
        self.meta.set_text('Установка выбранных пакетов')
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
            self.result.set_text('Для повторной попытки нажмите «Проверить снова».')
            buf=self.log.get_buffer()
            self.text=self.status.get_text()+'\n'+buf.get_text(*buf.get_bounds(),False)
            self.copy.set_sensitive(True)
        return False

    def start(self,*args):
        if self.installing or self.scanning or self.restart_tag: return
        self.scanning=True
        if args: self.result.set_visible(False)
        self.update.set_sensitive(False)
        self.preview.set_visible(False)
        self.preview.set_expanded(False)
        self.go.set_sensitive(False)
        self.copy.set_sensitive(False)
        self.copy.set_label('Скопировать отчёт')
        self.spin.start()
        self.revealers.clear()
        self.notice.remove_css_class('warn')
        self.notice.set_text(NOTICE)
        self.status.set_text('Идёт проверка…')
        self.meta.set_text('Оборудование и версии пакетов')
        self.go.set_label('Проверяю…')
        self.scroll.set_child(None)
        def worker():
            try: result=scan()
            except Exception as e: result=([],['Ошибка сканирования — '+str(e)],None,{})
            GLib.idle_add(self.show,*result)
        threading.Thread(target=worker,daemon=True).start()
    def show(self,cards,notes,changes,urls):
        self.urls=urls
        self.scanning=False
        self.spin.stop()
        if self.restart_tag:
            self.schedule_restart()
            return False
        self.go.set_sensitive(True)
        self.copy.set_sensitive(True)
        status,rows=describe(cards,notes,changes)
        self.text=report(status,rows,notes)
        self.go.set_label('Проверить снова')
        self.status.set_text(status)
        self.meta.set_text(f'Устройств: {len(rows)}   ·   К установке: {len(urls)}   ·   '+datetime.now().strftime('%H:%M'))
        self.revealers.clear()
        content=box(gap=12)
        self.scroll.set_child(content)
        blocked=[n for n in notes if 'пропущена' in n or 'отключена' in n]
        for note in notes:
            if note not in blocked: content.append(label(note,'warn'))
        if blocked:
            self.notice.set_text(' '.join(blocked))
            self.notice.add_css_class('warn')
        elif changes and not urls:
            self.notice.set_text('Установка недоступна. Проверьте зависимости пакетов.')
        elif changes is None:
            self.notice.set_text('Нет данных об обновлениях. Повторите проверку.')
        elif not changes:
            self.notice.set_text('Для отслеживаемых пакетов обновлений нет.')
        for priority,name,info,lines in rows:
            panel=box()
            panel.add_css_class('panel')
            top=box(True)
            top.append(instrument(priority))
            title=box(gap=3)
            title.set_hexpand(True)

            title.append(label(name,'title'))
            title.append(label(info.strip(),'muted'))
            top.append(title)
            count=sum(bool(n) for p,v,n in lines)
            ready=sum(p in urls for p,_,_ in lines)
            if ready: badge=label('К установке · '+str(ready),'tag')
            elif count: badge=label('Есть ограничения','blocked')
            elif changes is None or not lines: badge=label('Нет данных','muted')
            else: badge=label('Актуально','tag')
            badge.set_wrap(False)
            badge.set_valign(Gtk.Align.CENTER)
            top.append(badge)
            panel.append(top)

            rest=box()
            for p,v,new in lines:
                line=box(True)
                line.append(label(p,'',True))
                line.append(label(v+('  →  '+new if new else ''),'green' if new else 'muted'))
                (panel if new else rest).append(line)
            if rest.get_first_child():
                caption='Остальные пакеты' if count else 'Установленные пакеты'
                more=Gtk.ToggleButton(label='▸  '+caption)
                more.add_css_class('details')
                more.set_halign(Gtk.Align.START)
                details=self.reveal(rest,Gtk.RevealerTransitionType.SLIDE_DOWN)
                def toggle(button,rev=details,text=caption):
                    visible=button.get_active()
                    button.set_label(('▾  ' if visible else '▸  ')+text)
                    rev.set_reveal_child(visible)
                more.connect('toggled',toggle)
                panel.append(more)
                panel.append(details)
            fade=self.reveal(panel,Gtk.RevealerTransitionType.CROSSFADE)
            content.append(fade)
            if self.animate:
                def enter(widget=fade):
                    widget.set_reveal_child(True)
                    return False
                GLib.timeout_add(45+65*len([r for r in self.revealers if r.get_transition_type()==Gtk.RevealerTransitionType.CROSSFADE]),enter)
            else:
                fade.set_reveal_child(True)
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
