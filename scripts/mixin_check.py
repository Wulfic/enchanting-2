"""Check every registered mixin's targets against a Minecraft jar's bytecode, without starting the game.

Phase 14 (gotchas.md 2026-12-16 "Phase 14"). A mixin whose target moved can compile clean and only fail when the game
loads it: on 26.4 this found `DispenseItemBehavior$3` gone and `Mth.clamp` replaced by `Math.clamp` before any test ran.
It is a porting aid that answers in about a minute; GameTests and the dev server stay the proof.

  python scripts/mixin_check.py --src DIR [--src DIR ...] --config MIXINS_JSON [...] --jar JAR [--jar JAR ...]
      [--javap PATH]
  python scripts/mixin_check.py --self-test
  ./gradlew :<node>:mixinCheck      (gradle/common.gradle: the node's generated sources, built configs and jars)

--src: Stonecutter's generated sources for one node (versions/<node>/build/generated/stonecutter/<set>/java), so the
`//?` branches are already resolved. --config: the node's built (expanded) mixin configs; only mixins they register are
checked, because a band-only mixin is not loaded elsewhere. --jar: Minecraft (and loader) jars of that node.

Per @Mixin: each target class exists. Per injector (@Inject, @WrapOperation, @ModifyArg, ...): a method matching each
selector exists in the target or a superclass, and each @At INVOKE / FIELD / INVOKE_ASSIGN target is referenced by that
method's bytecode. @Shadow, @Accessor and @Invoker members exist. Not checked: NEW targets, ordinals, slices, locals.

Exit 0 = every selector found · 1 = at least one problem (one line each) · 2 = nothing proven (no javap, no mixin or
no selector checked, a --src or --config that does not exist).
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

INJECTORS = ('Inject', 'WrapOperation', 'WrapWithCondition', 'ModifyExpressionValue', 'ModifyArg', 'ModifyArgs',
             'ModifyVariable', 'ModifyReturnValue', 'ModifyConstant', 'Redirect', 'WrapMethod', 'ModifyReceiver')
AT_KINDS = ('INVOKE', 'FIELD', 'INVOKE_ASSIGN')


def log(msg):
    print('mixin-check: ' + msg, flush=True)


class Bytecode:
    """javap output per class, cached. A missing class is None."""

    def __init__(self, javap, jars):
        self.javap = javap
        self.cp = os.pathsep.join(jars)
        self.cache = {}

    def text(self, cls):
        if cls not in self.cache:
            cmd = [self.javap, '-p', '-c', '-s'] + (['-cp', self.cp] if self.cp else []) + [cls]
            r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace')
            self.cache[cls] = r.stdout if r.returncode == 0 and r.stdout.strip() else None
        return self.cache[cls]

    def methods(self, cls):
        """[(name, descriptor, body, declaring class)] declared in cls and its superclasses."""
        out, seen = [], set()
        while cls and cls not in seen:
            seen.add(cls)
            text = self.text(cls)
            if text is None:
                break
            declarer = cls
            cur = None
            for line in text.splitlines():
                if line.rstrip() == '  static {};':
                    cur = ['<clinit>', None, [], declarer]
                    out.append(cur)
                    continue
                m = re.match(r'^  (?! )(?:.*? )?([\w$.]+)\((.*)\)(?: throws .*)?;$', line)
                if m:
                    name = '<init>' if m.group(1) == cls else m.group(1).split('.')[-1]
                    cur = [name, None, [], declarer]
                    out.append(cur)
                elif cur is not None and line.strip().startswith('descriptor:') and cur[1] is None:
                    cur[1] = line.strip().split(':', 1)[1].strip()
                elif cur is not None:
                    cur[2].append(line)
            sm = re.search(r'class \S+ extends ([\w.$]+)', text)
            cls = sm.group(1) if sm and sm.group(1) != 'java.lang.Object' else None
        return [(n, d, '\n'.join(b), c) for n, d, b, c in out]

    def fields(self, cls):
        return set(re.findall(r'^  [^(]*?\b([\w$]+);$', self.text(cls) or '', re.M))


def strip_comments(src):
    src = re.sub(r'/\*.*?\*/', '', src, flags=re.S)
    return re.sub(r'(?m)//.*$', '', src)


def join_strings(expr):
    return ''.join(re.findall(r'"((?:[^"\\]|\\.)*)"', expr))


def balanced(src, start):
    depth = 0
    for i in range(start, len(src)):
        if src[i] == '(':
            depth += 1
        elif src[i] == ')':
            depth -= 1
            if depth == 0:
                return src[start:i + 1]
    return src[start:]


def resolve(simple, imps, pkg):
    if simple in imps:
        return imps[simple]
    head, _, rest = simple.partition('.')
    if head in imps:
        return imps[head] + ('$' + rest.replace('.', '$') if rest else '')
    if '.' not in simple and pkg:
        return pkg + '.' + simple
    return simple


def registered_mixins(configs):
    names = set()
    for c in configs:
        data = json.loads(Path(c).read_text(encoding='utf-8'))
        for key in ('mixins', 'client', 'server'):
            for entry in data.get(key, []):
                names.add(data['package'] + '.' + entry)
    return names


def check(roots, configs, bytecode):
    """Returns (problems, mixins checked, selectors checked)."""
    registered = registered_mixins(configs) if configs else None
    problems, mixins, checked = [], 0, 0
    for root in roots:
        for path in sorted(Path(root).rglob('*.java')):
            src = strip_comments(path.read_text(encoding='utf-8'))
            mm = re.search(r'@Mixin\s*\(', src)
            if not mm:
                continue
            pkg = (re.search(r'package\s+([\w.]+);', src) or [None, ''])[1]
            if registered is not None and pkg + '.' + path.stem not in registered:
                continue
            mixins += 1
            imps = {m.group(1).split('.')[-1]: m.group(1) for m in re.finditer(r'import\s+([\w.]+);', src)}
            mixin_args = balanced(src, mm.end() - 1)
            targets = [resolve(c, imps, pkg) for c in re.findall(r'([\w.]+)\.class', mixin_args)]
            tm = re.search(r'targets\s*=\s*(\{[^}]*\}|"[^"]*")', mixin_args)
            if tm:
                targets += [t.replace('/', '.') for t in re.findall(r'"([^"]+)"', tm.group(1))]
            rel = path.name
            for t in targets:
                if bytecode.text(t) is None:
                    problems.append(f'{rel}: target class {t} does not exist')
            targets = [t for t in targets if bytecode.text(t) is not None]
            if not targets:
                continue
            for am in re.finditer(r'@(' + '|'.join(INJECTORS) + r')\s*\(', src):
                ann = balanced(src, am.end() - 1)
                mexpr = re.search(r'method\s*=\s*(\{[^}]*\}|(?:"(?:[^"\\]|\\.)*"\s*\+?\s*)+)', ann)
                if not mexpr:
                    problems.append(f'{rel}: @{am.group(1)} has no method = "..." this checker can read')
                    continue
                selectors = re.findall(r'"([^"]+)"', mexpr.group(1)) if mexpr.group(1).startswith('{') \
                    else [join_strings(mexpr.group(1))]
                at_targets = []
                for at in re.finditer(r'@At\s*\(', ann):
                    body = balanced(ann, at.end() - 1)
                    tv = re.search(r'target\s*=\s*((?:"(?:[^"\\]|\\.)*"\s*\+?\s*)+)', body)
                    val = re.search(r'value\s*=\s*"(\w+)"|^\(\s*"(\w+)"', body)
                    kind = (val.group(1) or val.group(2)) if val else ''
                    if tv and kind in AT_KINDS:
                        at_targets.append((kind, join_strings(tv.group(1))))
                for t in targets:
                    ms = bytecode.methods(t)
                    for sel in selectors:
                        checked += 1
                        name, desc = (sel.split('(', 1)[0], '(' + sel.split('(', 1)[1]) if '(' in sel else (sel, None)
                        pat = re.compile('^' + re.escape(name).replace(r'\*', '.*') + '$')
                        hits = [m for m in ms if pat.match(m[0]) and (desc is None or m[1] == desc)]
                        if not hits:
                            problems.append(f'{rel}: @{am.group(1)} method "{sel}" not found in {t}')
                            continue
                        for kind, target in at_targets:
                            tm2 = re.match(r'L([\w/$]+);([\w$<>]+):?(.*)$', target)
                            if not tm2:
                                problems.append(f'{rel}: @{am.group(1)} "{sel}": @At target "{target}" unreadable')
                                continue
                            owner, member, mdesc = tm2.group(1), tm2.group(2), tm2.group(3)
                            member = '"<init>"' if member == '<init>' else member
                            # javap leaves the owner out when it is the declaring class itself; Mixin matches the
                            # owner exactly, so an unqualified line counts only for that class (26.4's rocket calls its
                            # own setDeltaMovement(Vec3), not LivingEntity's).
                            owned = f'{owner}.{member}:{mdesc}'
                            unqualified = (f'// Method {member}:{mdesc}', f'// Field {member}:{mdesc}')
                            ok = any(owned in b or (owner.replace('/', '.') == c and any(u in b for u in unqualified))
                                     for _, _, b, c in hits)
                            if not ok:
                                problems.append(f'{rel}: @{am.group(1)} "{sel}" in {t}: no {kind} {target}')
            for sm in re.finditer(r'@Shadow[^;{]*?\b([\w$]+)\s*(;|\()', src):
                member = sm.group(1)
                if sm.group(2) == ';':
                    if not any(member in bytecode.fields(t) for t in targets):
                        problems.append(f'{rel}: @Shadow field {member} not in {targets}')
                elif not any(any(m[0] == member for m in bytecode.methods(t)) for t in targets):
                    problems.append(f'{rel}: @Shadow method {member} not in {targets}')
            for am in re.finditer(r'@(Accessor|Invoker)\s*\(\s*"([\w$]+)"', src):
                member = am.group(2)
                if am.group(1) == 'Accessor':
                    if not any(member in bytecode.fields(t) for t in targets):
                        problems.append(f'{rel}: @Accessor {member} not in {targets}')
                elif not any(any(m[0] == member for m in bytecode.methods(t)) for t in targets):
                    problems.append(f'{rel}: @Invoker {member} not in {targets}')
    return problems, mixins, checked


def find_javap(explicit):
    if explicit:
        return explicit if Path(explicit).is_file() else None
    home = os.environ.get('JAVA_HOME')
    if home:
        for name in ('javap', 'javap.exe'):
            p = Path(home) / 'bin' / name
            if p.is_file():
                return str(p)
    return shutil.which('javap')


def exists(path):
    """Path.exists, also past Windows' 260-character limit (Loom's 1.21.11 jar paths reach 261; javap reads them)."""
    if os.name == 'nt':
        return os.path.exists('\\\\?\\' + os.path.abspath(path))
    return os.path.exists(path)


def run(roots, configs, jars, javap):
    for p in list(roots) + list(configs) + list(jars):
        if not exists(p):
            log(f'{p} does not exist: nothing proven')
            return 2
    problems, mixins, checked = check(roots, configs, Bytecode(javap, jars))
    for p in problems:
        print(p)
    log(f'{len(problems)} problem(s); {mixins} mixin(s), {checked} injector selector(s) checked')
    if mixins == 0 or checked == 0:
        log('no mixin or no selector checked: nothing proven')
        return 2
    return 1 if problems else 0


# Self-test: JDK classes stand in for Minecraft, so it needs no game jar. Each case is a mixin source with the problem
# count it must produce; a checker that stops seeing one kind of break turns a case WRONG.
HEAD = 'package t;\nimport java.util.ArrayList;\nimport org.spongepowered.asm.mixin.Mixin;\n'
CASES = [
    ('all present', 0, HEAD + '''@Mixin(ArrayList.class) class M {
        @Inject(method = "add(Ljava/lang/Object;)Z", at = @At("HEAD")) void a() {}
        @WrapOperation(method = "trimToSize", at = @At(value = "INVOKE",
            target = "Ljava/util/Arrays;copyOf([Ljava/lang/Object;I)[Ljava/lang/Object;")) void b() {}
        @ModifyExpressionValue(method = "trimToSize", at = @At(value = "FIELD",
            target = "Ljava/util/ArrayList;size:I")) void c() {}
        @Shadow int size;
        // @Inject(method = "commentedOut", at = @At("HEAD"))
    }'''),
    ('missing class', 1, HEAD + '@Mixin(targets = "java.util.NoSuchClass") class M {}'),
    ('missing method', 1, HEAD + '@Mixin(ArrayList.class) class M { @Inject(method = "noSuchMethod", at = @At("HEAD")) void a() {} }'),
    ('wrong descriptor', 1, HEAD + '@Mixin(ArrayList.class) class M { @Inject(method = "add(I)Z", at = @At("HEAD")) void a() {} }'),
    ('missing INVOKE', 1, HEAD + '''@Mixin(ArrayList.class) class M { @WrapOperation(method = "trimToSize",
        at = @At(value = "INVOKE", target = "Ljava/util/Arrays;sort([I)V")) void a() {} }'''),
    # ArrayList.add(Object) calls its own private add(Object, Object[], int): javap prints that call with no owner.
    ('own call, other owner', 1, HEAD + '''@Mixin(ArrayList.class) class M { @WrapOperation(method = "add(Ljava/lang/Object;)Z",
        at = @At(value = "INVOKE", target = "Ljava/util/LinkedList;add(Ljava/lang/Object;[Ljava/lang/Object;I)V")) void a() {} }'''),
    ('own call, own owner', 0, HEAD + '''@Mixin(ArrayList.class) class M { @WrapOperation(method = "add(Ljava/lang/Object;)Z",
        at = @At(value = "INVOKE", target = "Ljava/util/ArrayList;add(Ljava/lang/Object;[Ljava/lang/Object;I)V")) void a() {} }'''),
    ('missing @Shadow', 1, HEAD + '@Mixin(ArrayList.class) class M { @Shadow int noSuchField; }'),
    ('missing @Accessor', 1, HEAD + '@Mixin(ArrayList.class) interface M { @Accessor("noSuchField") int x(); }'),
]


def self_test(javap):
    failures = 0
    with tempfile.TemporaryDirectory(prefix='mixin-check-') as tmp:
        for i, (name, want, source) in enumerate(CASES):
            root = Path(tmp) / f'case{i}'
            (root / 't').mkdir(parents=True)
            (root / 't' / 'M.java').write_text(source, encoding='utf-8')
            problems, _, _ = check([root], [], Bytecode(javap, []))
            ok = len(problems) == want
            failures += not ok
            log(f'self-test {name:<22} want {want} got {len(problems)} {"ok" if ok else "WRONG " + str(problems)}')
        # A mixin its config doesn't register is not checked (band-only mixins).
        root = Path(tmp) / 'case0'
        cfg = Path(tmp) / 'unregistered.mixins.json'
        cfg.write_text(json.dumps({'package': 't', 'mixins': ['Other']}), encoding='utf-8')
        (root / 't' / 'M.java').write_text(CASES[1][2], encoding='utf-8')
        problems, mixins, _ = check([root], [cfg], Bytecode(javap, []))
        ok = not problems and mixins == 0
        failures += not ok
        log(f'self-test {"unregistered":<22} want 0 mixins got {mixins} {"ok" if ok else "WRONG"}')
        # Nothing checked is exit 2, never 0.
        empty = Path(tmp) / 'empty'
        empty.mkdir()
        got = run([empty], [], [], javap)
        failures += got != 2
        log(f'self-test {"nothing checked":<22} want exit 2 got {got} {"ok" if got == 2 else "WRONG"}')
    log('self-test: ' + ('PASS' if failures == 0 else f'{failures} WRONG'))
    return 0 if failures == 0 else 1


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--src', action='append', default=[])
    p.add_argument('--config', action='append', default=[])
    p.add_argument('--jar', action='append', default=[])
    p.add_argument('--javap')
    p.add_argument('--self-test', action='store_true')
    a = p.parse_args()
    javap = find_javap(a.javap)
    if javap is None:
        log('javap not found (set JAVA_HOME or pass --javap): nothing proven')
        return 2
    if a.self_test:
        return self_test(javap)
    if not a.src or not a.jar:
        log('--src and --jar are required: nothing proven')
        return 2
    return run(a.src, a.config, a.jar, javap)


if __name__ == '__main__':
    sys.exit(main())
