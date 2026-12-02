# Software License Agreement (BSD License)
#
# Copyright (c) 2026, Open Source Robotics Foundation, Inc.
# All rights reserved.
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions
# are met:
#
#  * Redistributions of source code must retain the above copyright
#    notice, this list of conditions and the following disclaimer.
#  * Redistributions in binary form must reproduce the above
#    copyright notice, this list of conditions and the following
#    disclaimer in the documentation and/or other materials provided
#    with the distribution.
#  * Neither the name of Open Source Robotics Foundation, Inc. nor
#    the names of its contributors may be used to endorse or promote
#    products derived from this software without specific prior
#    written permission.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
# "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
# LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS
# FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE
# COPYRIGHT OWNER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT,
# INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING,
# BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
# LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
# CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT
# LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN
# ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
# POSSIBILITY OF SUCH DAMAGE.

# REP 159 (distribution extensions): a distribution in format 3 can extend
# parent distributions, as a 'binary_import' (it uses the parent's binaries)
# or a 'source_rebuild' (it rebuilds the parent's packages). The rosdistro
# library merges the parents into the child and records in 'origin_distro'
# which distribution releases each repository.

import logging

import pytest
from rosdistro import get_distribution_file, get_index
from rosdistro.distribution import Distribution
from rosdistro.distribution_file import DistributionFile
from rosdistro.source_repository_cache import SourceRepositoryCache

from rosinstall_generator import generator
from rosinstall_generator.cli import main
from rosinstall_generator.distro import get_binary_import_parent_packages
from rosinstall_generator.generator import generate_rosinstall

requires_rep159 = pytest.mark.skipif(
    not hasattr(DistributionFile, 'merge_extends'),
    reason='needs the REP 159 rosdistro (distribution format 3 with extends)')

# released package -> its dependencies
PACKAGES = {
    'base_core': [],
    'base_msgs': ['base_core'],
    'base_srvs': [],
    'child_lib': ['base_msgs', 'base_srvs'],
    'child_app': ['child_lib', 'base_core', 'base_tools'],
}
# repository -> its released packages, if not only the one of its name
REPOSITORY_PACKAGES = {
    'base_interfaces': ['base_msgs', 'base_srvs'],
    # the fork of base_msgs that 'src_fork' releases itself
    'my_interfaces': ['base_msgs'],
}
# repository -> the packages only in its source
SOURCE_ONLY_PACKAGES = {
    'base_interfaces': ['base_tools'],
}
PARENT_REPOSITORIES = ['base_core', 'base_interfaces']
PARENT_PACKAGES = ['base_core', 'base_msgs', 'base_srvs']
CHILD_PACKAGES = ['child_app', 'child_lib']
# released without a version, as rosdistro does for a release that fails
UNRELEASED_PACKAGES = {
    'child_wip': ['child_lib', 'base_core'],
}
# 'mid' binary_imports 'base', 'top' binary_imports 'mid'
MID_PACKAGES = {
    'mid_lib': ['base_msgs'],
}
TOP_PACKAGES = {
    'top_app': ['mid_lib', 'base_core'],
}
DEPENDS = dict(PACKAGES, base_tools=[])
DEPENDS.update(UNRELEASED_PACKAGES)
DEPENDS.update(MID_PACKAGES)
DEPENDS.update(TOP_PACKAGES)
# released without a version by the parent of 'wip_child'
UNRELEASED_PARENT_PACKAGES = {
    'base_wip': [],
}
DEPENDS.update(UNRELEASED_PARENT_PACKAGES)


def _release(name, version='1.0.0-1'):
    lines = [
        '  %s:' % name,
        '    release:',
    ]
    if name in REPOSITORY_PACKAGES:
        lines.append('      packages: [%s]' % ', '.join(REPOSITORY_PACKAGES[name]))
    lines += [
        '      tags:',
        '        release: release/base/{package}/{version}',
        '      url: https://example.com/%s-release.git' % name,
    ]
    if version:
        lines.append('      version: %s' % version)
    return lines + [
        '    source:',
        '      type: git',
        '      url: https://example.com/%s.git' % name,
        '      version: main',
    ]


def _distribution(repo_names, extends=None, unreleased_names=(), parent='base'):
    lines = ['%YAML 1.1', '---']
    if extends:
        lines += [
            'extends:',
            '- distro_name: %s' % parent,
            '  extension_method: %s' % extends,
        ]
    lines.append('repositories:')
    for name in repo_names:
        lines += _release(name)
    for name in unreleased_names:
        lines += _release(name, version=None)
    lines += ['type: distribution', 'version: %d' % (3 if extends else 2)]
    return '\n'.join(lines) + '\n'


def _package_xml(name):
    depends = ''.join('  <depend>%s</depend>\n' % d for d in DEPENDS[name])
    return (
        '<?xml version="1.0"?>\n'
        '<package format="2">\n'
        '  <name>%s</name>\n'
        '  <version>1.0.0</version>\n'
        '  <description>%s</description>\n'
        '  <maintainer email="maintainer@example.com">Maintainer</maintainer>\n'
        '  <license>BSD</license>\n'
        '%s'
        '</package>\n') % (name, name, depends)


def _source_manifest_provider(source_repo):
    repo_name = source_repo.url.rsplit('/', 1)[1][:-len('.git')]
    data = {'_ref': 'main'}
    for name in REPOSITORY_PACKAGES.get(repo_name, [repo_name]) + \
            SOURCE_ONLY_PACKAGES.get(repo_name, []):
        data[name] = (name, _package_xml(name))
    return SourceRepositoryCache(data)


@pytest.fixture(scope='module')
def index_url(tmp_path_factory):
    path = tmp_path_factory.mktemp('rep159_index')
    distributions = {
        'base': _distribution(PARENT_REPOSITORIES),
        'bin_child': _distribution(
            CHILD_PACKAGES, 'binary_import', UNRELEASED_PACKAGES),
        'src_child': _distribution(CHILD_PACKAGES, 'source_rebuild'),
        # rebuilds base, and lists one of its repositories itself
        'src_override': _distribution(
            CHILD_PACKAGES + ['base_core'], 'source_rebuild'),
        # rebuilds base, and releases one of its packages from its own fork
        'src_fork': _distribution(
            ['child_lib', 'my_interfaces'], 'source_rebuild'),
        'mid': _distribution(list(MID_PACKAGES), 'binary_import'),
        'top': _distribution(
            list(TOP_PACKAGES), 'binary_import', parent='mid'),
        'wip_base': _distribution(
            ['base_core'], unreleased_names=list(UNRELEASED_PARENT_PACKAGES)),
        'wip_child': _distribution(
            ['child_lib'], 'binary_import', parent='wip_base'),
    }
    index = ['%YAML 1.1', '---', 'distributions:']
    for name, content in distributions.items():
        (path / ('%s.yaml' % name)).write_text(content)
        index += [
            '  %s:' % name,
            '    distribution: [%s.yaml]' % name,
            '    distribution_status: active',
            '    distribution_type: ros2',
            '    python_version: 3',
        ]
    index += ['type: index', 'version: 4']
    (path / 'index.yaml').write_text('\n'.join(index) + '\n')
    return (path / 'index.yaml').as_uri()


@pytest.fixture
def use_distro(index_url, monkeypatch):
    """Make the generator use one distribution of the test index."""
    def use(name, source=False, parent_source=True):
        """
        :param parent_source: False to leave out the source packages of the
          repositories taken from the distributions it extends, as with a
          parent whose cache has no source manifests (official Lyrical)
        """
        dist_file = get_distribution_file(get_index(index_url), name)
        distro = Distribution(
            dist_file,
            manifest_providers=[lambda _dist, _repo, pkg: _package_xml(pkg)],
            source_manifest_providers=[_source_manifest_provider])
        if source:
            # load the source packages, as the distribution cache does
            for repo_name, repo in distro.repositories.items():
                if not parent_source and getattr(repo, 'extension_method', None):
                    continue
                if repo.source_repository:
                    distro.get_source_repo_package_xmls(repo_name)
        monkeypatch.setattr(generator, '_wet_distro', distro)
    return use


def _names(rosinstall_data):
    """Return the package names: the last part of each local-name."""
    return {
        list(entry.values())[0]['local-name'].split('/')[-1]
        for entry in rosinstall_data}


def test_parent_distribution_is_unchanged(use_distro):
    use_distro('base')
    data = generate_rosinstall('base', ['base_msgs'], deps=True)
    assert _names(data) == {'base_msgs', 'base_core'}


def test_parent_distribution_all_is_unchanged(use_distro, caplog):
    """Without binary_import parents, 'ALL' and '--repos ALL' select all."""
    use_distro('base')
    with caplog.at_level(logging.INFO, logger='rosinstall_generator'):
        assert _names(generate_rosinstall('base', ['ALL'])) == \
            set(PARENT_PACKAGES)
        assert _names(generate_rosinstall('base', [], repo_names=['ALL'])) == \
            set(PARENT_PACKAGES)
    assert caplog.text == ''


@requires_rep159
def test_deps_stop_at_binary_import_parent(use_distro):
    use_distro('bin_child')
    data = generate_rosinstall('bin_child', ['child_app'], deps=True)
    assert _names(data) == {'child_app', 'child_lib'}


@requires_rep159
def test_deps_only_stop_at_binary_import_parent(use_distro):
    use_distro('bin_child')
    data = generate_rosinstall(
        'bin_child', ['child_app'], deps=True, deps_only=True)
    assert _names(data) == {'child_lib'}


@requires_rep159
def test_deps_stop_at_binary_import_parent_and_excludes(use_distro):
    use_distro('bin_child')
    data = generate_rosinstall(
        'bin_child', ['child_app'], deps=True, excludes=['child_lib'])
    assert _names(data) == {'child_app'}


@requires_rep159
def test_upstream_development_deps_stop_at_parent_source_packages(
        use_distro):
    """base_tools is only in the source of a binary_import repository."""
    use_distro('bin_child', source=True)
    data = generate_rosinstall(
        'bin_child', ['child_app'], deps=True, upstream_source_version=True)
    assert _names(data) == {'child_app', 'child_lib'}


@requires_rep159
def test_upstream_development_walks_parent_without_source_manifests(
        use_distro):
    use_distro('src_child', source=True, parent_source=False)
    data = generate_rosinstall(
        'src_child', ['child_app'], deps=True, upstream_source_version=True)
    assert _names(data) == {
        'child_app', 'child_lib', 'base_core', 'base_interfaces'}


@requires_rep159
def test_upstream_development_knows_named_parent_package(use_distro):
    use_distro('bin_child', source=True, parent_source=False)
    data = generate_rosinstall(
        'bin_child', ['child_lib', 'base_msgs'], upstream_source_version=True)
    assert _names(data) == {'child_lib', 'base_interfaces'}


@requires_rep159
def test_upstream_development_deps_up_to_crosses_parent(use_distro):
    use_distro('src_child', source=True, parent_source=False)
    data = generate_rosinstall(
        'src_child', ['child_app'], deps_up_to=['base_core'], wet_only=True,
        upstream_source_version=True)
    assert _names(data) == {'child_app', 'child_lib', 'base_interfaces'}


@requires_rep159
def test_upstream_development_walks_own_override_through_source(use_distro):
    """base_core is listed by the child, so it is its own."""
    use_distro('src_override', source=True, parent_source=False)
    data = generate_rosinstall(
        'src_override', ['child_app'], deps=True,
        upstream_source_version=True)
    assert _names(data) == {
        'child_app', 'child_lib', 'base_core', 'base_interfaces'}


def _url(repo_name):
    return 'https://example.com/%s.git' % repo_name


def _entries(rosinstall_data):
    """Return local-name -> (uri, version)."""
    return {
        e['local-name']: (e['uri'], e['version'])
        for e in (list(entry.values())[0] for entry in rosinstall_data)}


def _expected(own, parents):
    """Own repositories at their branch, parent ones at their release."""
    expected = {n: (_url(n), 'main') for n in own}
    expected.update({n: (_url(n), '1.0.0') for n in parents})
    return expected


@requires_rep159
def test_upstream_development_gives_parents_their_release(use_distro):
    use_distro('src_child', source=True, parent_source=False)
    data = generate_rosinstall(
        'src_child', ['child_app'], deps=True, upstream_source_version=True)
    assert _entries(data) == _expected(
        ['child_app', 'child_lib'], ['base_core', 'base_interfaces'])


@requires_rep159
def test_upstream_development_gives_parents_their_release_with_source_manifests(
        use_distro):
    """A source_rebuild child rebuilds what its parent released."""
    use_distro('src_child', source=True)
    data = generate_rosinstall(
        'src_child', ['child_app'], deps=True, upstream_source_version=True)
    assert _entries(data) == _expected(
        ['child_app', 'child_lib'], ['base_core', 'base_interfaces'])


@requires_rep159
def test_upstream_development_gives_binary_import_parents_their_release(
        use_distro):
    use_distro('bin_child', source=True, parent_source=False)
    data = generate_rosinstall(
        'bin_child', ['child_app'], deps=True, upstream_source_version=True,
        include_binary_import_parents=True)
    assert _entries(data) == _expected(
        ['child_app', 'child_lib'], ['base_core', 'base_interfaces'])


@requires_rep159
def test_upstream_development_gives_every_ancestor_its_release(use_distro):
    use_distro('top', source=True, parent_source=False)
    data = generate_rosinstall(
        'top', ['top_app'], deps=True, upstream_source_version=True,
        include_binary_import_parents=True)
    assert _entries(data) == _expected(
        ['top_app'], ['mid_lib', 'base_core', 'base_interfaces'])


@requires_rep159
def test_upstream_development_keeps_own_override_at_its_branch(use_distro):
    use_distro('src_override', source=True, parent_source=False)
    data = generate_rosinstall(
        'src_override', ['child_app'], deps=True,
        upstream_source_version=True)
    assert _entries(data) == _expected(
        ['child_app', 'child_lib', 'base_core'], ['base_interfaces'])


@requires_rep159
def test_upstream_development_repos_all_with_parents(use_distro):
    use_distro('bin_child', source=True, parent_source=False)
    data = generate_rosinstall(
        'bin_child', [], repo_names=['ALL'], upstream_source_version=True,
        include_binary_import_parents=True)
    assert _entries(data) == _expected(
        ['child_app', 'child_lib', 'child_wip'],
        ['base_core', 'base_interfaces'])


@requires_rep159
def test_upstream_development_unreleased_parent_repository_gets_its_branch(
        use_distro, caplog):
    use_distro('wip_child', source=True, parent_source=False)
    with caplog.at_level(logging.INFO, logger='rosinstall_generator'):
        data = generate_rosinstall(
            'wip_child', [], repo_names=['child_lib', 'base_wip'],
            upstream_source_version=True)
    assert _entries(data) == _expected(['child_lib', 'base_wip'], [])
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [(
        logging.WARNING,
        'The following repositories of the distributions this one extends '
        'have no release and get their development version: base_wip')]


@requires_rep159
def test_upstream_development_own_fork_of_parent_package_wins(use_distro):
    """base_msgs is in the source of both my_interfaces and base_interfaces."""
    use_distro('src_fork', source=True)
    data = generate_rosinstall(
        'src_fork', ['child_lib'], deps=True, upstream_source_version=True)
    assert _entries(data) == _expected(
        ['child_lib', 'my_interfaces'], ['base_interfaces', 'base_core'])


@requires_rep159
def test_upstream_development_named_own_fork_of_parent_package(use_distro):
    use_distro('src_fork', source=True)
    data = generate_rosinstall(
        'src_fork', ['base_msgs'], upstream_source_version=True)
    assert _entries(data) == _expected(['my_interfaces'], [])


def test_upstream_development_without_parents_is_unchanged(use_distro):
    use_distro('base', source=True)
    data = generate_rosinstall(
        'base', ['base_msgs'], deps=True, upstream_source_version=True)
    assert _entries(data) == _expected(['base_core', 'base_interfaces'], [])


@requires_rep159
def test_deps_walk_into_source_rebuild_parent(use_distro):
    use_distro('src_child')
    data = generate_rosinstall('src_child', ['child_app'], deps=True)
    assert _names(data) == set(PACKAGES)


@requires_rep159
def test_deps_include_binary_import_parents_on_request(use_distro):
    use_distro('bin_child')
    data = generate_rosinstall(
        'bin_child', ['child_app'], deps=True,
        include_binary_import_parents=True)
    assert _names(data) == set(PACKAGES)


@requires_rep159
def test_named_parent_package_is_kept(use_distro):
    use_distro('bin_child')
    data = generate_rosinstall('bin_child', ['child_lib', 'base_msgs'])
    assert _names(data) == {'child_lib', 'base_msgs'}


@requires_rep159
def test_named_parent_package_keeps_no_dependencies(use_distro, caplog):
    use_distro('bin_child')
    with caplog.at_level(logging.INFO, logger='rosinstall_generator'):
        data = generate_rosinstall('bin_child', ['base_msgs'], deps=True)
    assert _names(data) == {'base_msgs'}
    assert 'Not adding the dependencies of the named package' in caplog.text
    assert 'base_msgs' in caplog.text


@requires_rep159
def test_warns_that_named_parent_packages_get_no_dependencies(
        use_distro, caplog):
    """Less than was asked for: a warning, also without logging set up."""
    use_distro('bin_child')
    with caplog.at_level(logging.INFO, logger='rosinstall_generator'):
        generate_rosinstall('bin_child', ['base_msgs'], deps=True)
    assert [r.levelno for r in caplog.records] == [logging.WARNING]


@requires_rep159
def test_logs_the_routine_boundary_at_info(use_distro, caplog):
    use_distro('bin_child')
    with caplog.at_level(logging.INFO, logger='rosinstall_generator'):
        generate_rosinstall('bin_child', ['ALL'], deps=True)
    assert caplog.records
    assert {r.levelno for r in caplog.records} == {logging.INFO}


@requires_rep159
def test_deps_only_of_named_parent_package(use_distro, caplog):
    """The dependencies of base_msgs are left out, so nothing is left."""
    use_distro('bin_child')
    with caplog.at_level(logging.INFO, logger='rosinstall_generator'):
        data = generate_rosinstall(
            'bin_child', ['base_msgs'], deps=True, deps_only=True)
    assert _names(data) == set()
    assert 'kept' not in caplog.text
    assert 'Not adding the dependencies of the named package' in caplog.text
    assert '--include-binary-import-parents' in caplog.text


@requires_rep159
def test_deps_only_from_path_with_unreleased_package(use_distro, tmp_path):
    """A workspace package without a released version is not walked."""
    for name in ('child_app', 'child_wip'):
        (tmp_path / name).mkdir()
        (tmp_path / name / 'package.xml').write_text(_package_xml(name))
    use_distro('bin_child')
    data = generate_rosinstall(
        'bin_child', [], from_paths=[str(tmp_path)], deps=True,
        deps_only=True)
    assert _names(data) == {'child_lib'}


@requires_rep159
def test_deps_depth_logs_only_the_walked_dependencies(use_distro, caplog):
    """child_lib is at the depth limit: its dependencies are not walked."""
    use_distro('bin_child')
    with caplog.at_level(logging.INFO, logger='rosinstall_generator'):
        data = generate_rosinstall(
            'bin_child', ['child_app'], deps=True, deps_depth=1)
    assert _names(data) == {'child_app', 'child_lib'}
    assert 'base_core' in caplog.text
    assert 'base_msgs' not in caplog.text


@requires_rep159
def test_deps_up_to_keeps_own_packages_behind_parent_packages(use_distro):
    """child_lib depends on base_core only through base_msgs."""
    use_distro('bin_child')
    data = generate_rosinstall(
        'bin_child', ['child_app'], deps_up_to=['base_core'], wet_only=True)
    assert _names(data) == {'child_app', 'child_lib'}


@requires_rep159
def test_all_selects_own_packages(use_distro):
    use_distro('bin_child')
    assert _names(generate_rosinstall('bin_child', ['ALL'])) == \
        set(CHILD_PACKAGES)
    assert _names(generate_rosinstall(
        'bin_child', ['ALL'], include_binary_import_parents=True)) == \
        set(PACKAGES)


@requires_rep159
def test_repos_all_selects_own_repositories(use_distro):
    use_distro('bin_child')
    data = generate_rosinstall('bin_child', [], repo_names=['ALL'])
    assert _names(data) == set(CHILD_PACKAGES)


@requires_rep159
def test_repos_all_includes_binary_import_parents_on_request(use_distro):
    use_distro('bin_child')
    data = generate_rosinstall(
        'bin_child', [], repo_names=['ALL'],
        include_binary_import_parents=True)
    assert _names(data) == set(PACKAGES)


@requires_rep159
def test_named_parent_repository_is_kept(use_distro):
    use_distro('bin_child')
    data = generate_rosinstall(
        'bin_child', [], repo_names=['base_interfaces'], deps=True)
    assert _names(data) == {'base_msgs', 'base_srvs'}


@requires_rep159
def test_all_of_source_rebuild_child_keeps_parent_packages(use_distro):
    use_distro('src_child')
    assert _names(generate_rosinstall('src_child', ['ALL'])) == set(PACKAGES)


@requires_rep159
def test_logs_the_parent_packages_left_out(use_distro, caplog):
    use_distro('bin_child')
    with caplog.at_level(logging.INFO, logger='rosinstall_generator'):
        generate_rosinstall('bin_child', ['child_app'], deps=True)
    assert "'bin_child' uses as binaries released by base" in caplog.text
    assert 'base_core, base_msgs' in caplog.text
    assert '--include-binary-import-parents' in caplog.text


def _log(use_distro, caplog, distro_name, names, **kwargs):
    use_distro(distro_name)
    with caplog.at_level(logging.INFO, logger='rosinstall_generator'):
        data = generate_rosinstall(distro_name, names, **kwargs)
    return _names(data), caplog.text


@requires_rep159
def test_logs_one_dependency_left_out(use_distro, caplog):
    _, log = _log(
        use_distro, caplog, 'bin_child', ['child_app'], deps=True,
        deps_depth=1)
    assert 'Leaving out 1 dependency that' in log
    assert ': base_core. Install the binaries' in log


@requires_rep159
def test_logs_no_excluded_dependency_left_out(use_distro, caplog):
    _, log = _log(
        use_distro, caplog, 'bin_child', ['child_app'], deps=True,
        excludes=['base_core'])
    assert 'base_msgs' in log
    assert 'base_core' not in log


@requires_rep159
def test_logs_no_named_package_left_out(use_distro, caplog):
    names, log = _log(
        use_distro, caplog, 'bin_child', ['child_lib', 'base_msgs'],
        deps=True)
    assert names == {'child_lib', 'base_msgs'}
    assert 'Not adding the dependencies' in log
    assert log.count('base_msgs') == 1


@requires_rep159
def test_logs_the_dependencies_left_out_on_the_deps_up_to_path(
        use_distro, caplog):
    """base_core is the target, base_msgs on the way to it."""
    _, log = _log(
        use_distro, caplog, 'bin_child', ['child_app'],
        deps_up_to=['base_core'], wet_only=True)
    assert 'Leaving out 1 dependency that' in log
    assert ': base_msgs.' in log
    assert 'base_core' not in log


@requires_rep159
def test_logs_the_repositories_left_out_by_repos_all(use_distro, caplog):
    _, log = _log(use_distro, caplog, 'bin_child', [], repo_names=['ALL'])
    assert "'--repos ALL' leaves out 2 repositories whose packages" in log


@requires_rep159
def test_binary_import_packages_map_to_their_releasing_distribution(
        index_url):
    """top takes the packages of base through mid: base releases them."""
    distro = Distribution(get_distribution_file(get_index(index_url), 'top'))
    assert get_binary_import_parent_packages(distro) == {
        'mid_lib': 'mid', 'base_core': 'base', 'base_msgs': 'base',
        'base_srvs': 'base'}


@requires_rep159
def test_logs_the_distributions_releasing_the_binaries(use_distro, caplog):
    use_distro('top')
    with caplog.at_level(logging.INFO, logger='rosinstall_generator'):
        data = generate_rosinstall('top', ['top_app'], deps=True)
    assert _names(data) == {'top_app'}
    assert "'top' uses as binaries released by base, mid" in caplog.text
    assert 'parents (' not in caplog.text


@requires_rep159
def test_cli_option(use_distro, capsys):
    use_distro('bin_child')
    args = ['--rosdistro', 'bin_child', 'child_app', '--deps',
            '--format', 'repos']
    assert main(args) == 0
    out = capsys.readouterr().out
    assert 'child_lib' in out
    assert 'base_core' not in out and 'base_msgs' not in out

    assert main(args + ['--include-binary-import-parents']) == 0
    out = capsys.readouterr().out
    assert 'child_lib' in out and 'base_core' in out
