# Software License Agreement (BSD License)
#
# Copyright (c) 2013, Open Source Robotics Foundation, Inc.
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

import logging
import os
import re
import sys

from catkin_pkg.package import InvalidPackage, parse_package_string
from rosdistro import get_cached_distribution, get_index, get_index_url
from rosdistro.dependency_walker import DependencyWalker, SourceDependencyWalker
from rosdistro.manifest_provider import get_release_tag
from rosdistro.package import Package


def get_distro(distro_name):
    index = get_index(get_index_url())
    return get_cached_distribution(index, distro_name)


def get_package_names(distro):
    released_names = []
    unreleased_names = []
    for pkg_name, pkg in distro.release_packages.items():
        repo = distro.repositories[pkg.repository_name].release_repository
        if repo:
            if repo.version is not None:
                released_names.append(pkg_name)
            else:
                unreleased_names.append(pkg_name)
    return released_names, unreleased_names


def get_binary_import_parent_repositories(distro):
    """
    Return the repositories a distribution takes as binaries from others.

    REP 159 lets a distribution (format 3) extend parent distributions.
    rosdistro merges the repositories of the parents into it and sets
    ``origin_distro`` on each to the distribution that releases it: the
    distribution itself for its own repositories and for those it takes
    through a ``source_rebuild`` parent (it rebuilds them), and for those it
    takes through a ``binary_import`` parent, the distribution that released
    them there: the parent, or an ancestor the parent binary_imports in turn.
    The packages of the latter are meant to be installed as binaries, not
    built from source.

    The result is empty for a distribution without ``binary_import`` parents,
    and with a rosdistro without REP 159 support (no ``origin_distro``).

    :returns: a dict mapping each such repository name to its
      ``origin_distro``
    """
    repos = {}
    for repo_name, repo in distro.repositories.items():
        origin = getattr(repo, 'origin_distro', None)
        if origin and origin != distro.name:
            repos[repo_name] = origin
    return repos


def get_binary_import_parent_packages(distro):
    """
    Return the packages a distribution takes as binaries from others.

    These are the release and source packages of the repositories returned by
    get_binary_import_parent_repositories().

    :returns: a dict mapping each such package name to the ``origin_distro``
      of its repository
    """
    repos = get_binary_import_parent_repositories(distro)
    packages = {}
    for distro_packages in (distro.release_packages, distro.source_packages):
        for pkg_name, pkg in distro_packages.items():
            if pkg.repository_name in repos:
                packages[pkg_name] = repos[pkg.repository_name]
    return packages


def get_parent_repositories(distro):
    """
    Return the repositories a distribution takes from the ones it extends.

    REP 159: rosdistro sets ``extension_method`` on each repository it merges
    in from a parent distribution, ``source_rebuild`` or ``binary_import``,
    and leaves it unset on the distribution's own repositories, including
    the ones it lists itself over a parent's.

    The result is empty for a distribution without parents, and with a
    rosdistro without REP 159 support.

    :returns: a dict mapping each such repository name to its
      ``extension_method``
    """
    repos = {}
    for repo_name, repo in distro.repositories.items():
        extension_method = getattr(repo, 'extension_method', None)
        if extension_method:
            repos[repo_name] = extension_method
    return repos


def get_upstream_development_packages(distro):
    """
    Return the packages known when fetching the development versions.

    These are the packages in the source of the distribution's own
    repositories, and the released packages of the repositories it takes
    from the distributions it extends (get_parent_repositories()): those
    are taken at their release, and a parent's cache may have no source
    manifests at all. An own package wins over a parent one of the same
    name, also when an own repository of another name (a fork) holds it.

    :returns: a dict mapping each package name to its rosdistro package
    """
    parent_repos = get_parent_repositories(distro)
    if not parent_repos:
        return dict(distro.source_packages)
    packages = {}
    for pkg_name, pkg in distro.release_packages.items():
        if pkg.repository_name in parent_repos:
            packages[pkg_name] = pkg
    # rosdistro keeps one repository per source package name, a parent's
    # when it loads the parent's source manifests last: look in each own
    # repository instead (from the distribution cache, as source_packages)
    for repo_name, repo in distro.repositories.items():
        if repo_name in parent_repos or not repo.source_repository:
            continue
        for pkg_name in distro.get_source_repo_package_xmls(repo_name) or []:
            if pkg_name[0] != '_':
                packages[pkg_name] = Package(pkg_name, repo_name)
    return packages


class UpstreamDevelopmentDependencyWalker(SourceDependencyWalker):
    """
    Walk the source manifests of the distribution's own packages, and the
    release manifests of the packages it takes from the ones it extends.
    """

    def __init__(self, distribution_instance, evaluate_condition_context=None):
        super(UpstreamDevelopmentDependencyWalker, self).__init__(
            distribution_instance, evaluate_condition_context)
        self._parent_repos = get_parent_repositories(distribution_instance)
        self._known_packages = get_upstream_development_packages(distribution_instance)

    def _is_parent_package(self, pkg_name):
        return self._known_packages[pkg_name].repository_name in self._parent_repos

    def _get_package(self, pkg_name):
        if self._is_parent_package(pkg_name):
            return DependencyWalker._get_package(self, pkg_name)
        if pkg_name not in self._packages:
            # from the repository it is known in, which may not be the one
            # rosdistro's source_packages has for its name
            repo_name = self._known_packages[pkg_name].repository_name
            pkg_xml = self._distribution_instance.get_source_repo_package_xmls(repo_name)[pkg_name][1]
            try:
                self._packages[pkg_name] = parse_package_string(pkg_xml)
            except InvalidPackage as e:
                raise InvalidPackage(pkg_name + ': %s' % str(e))
        return self._packages[pkg_name]

    def _get_package_names(self):
        return self._known_packages.keys()

    def _get_package_repo(self, name):
        repo = self._distribution_instance.repositories[self._known_packages[name].repository_name]
        if self._is_parent_package(name):
            return repo.release_repository
        return repo.source_repository


# redirect all output to logger
class CustomLogger(object):

    def __init__(self):
        self.logger = logging.getLogger('rosinstall_generator.wet')
        self.linebuf = ''

    def write(self, buf):
        for line in buf.rstrip().splitlines():
            self.logger.log(logging.DEBUG, line.rstrip())


DEPEND_TYPES = ['buildtool', 'buildtool_export', 'build', 'build_export', 'run', 'test']


def get_recursive_dependencies(distro, package_names, excludes=None, limit_depth=None, source=False, reached_excludes=None):
    """
    Return the packages the given packages depend on recursively.

    :param reached_excludes: if a set is given, the excluded names that a
      walked package depends on directly are added to it
    """
    excludes = set(excludes or [])
    dependencies = set([])
    if source and distro.source_packages:
        walker = UpstreamDevelopmentDependencyWalker(distro)
    else:
        walker = DependencyWalker(distro)
    if reached_excludes is not None:
        # the walker calls get_depends for each package it walks
        get_depends = walker.get_depends

        def get_depends_recording_excludes(pkg_name, depend_type, ros_packages_only=False):
            depends = get_depends(pkg_name, depend_type, ros_packages_only=ros_packages_only)
            reached_excludes.update(depends & excludes)
            return depends
        walker.get_depends = get_depends_recording_excludes
    # redirect all stderr output to logger
    stderr = sys.stderr
    sys.stderr = CustomLogger()
    try:
        for pkg_name in package_names:
            try:
                dependencies |= walker.get_recursive_depends(
                    pkg_name,
                    DEPEND_TYPES,
                    ros_packages_only=True,
                    ignore_pkgs=dependencies | excludes, limit_depth=limit_depth)
            except AssertionError as e:
                raise RuntimeError("Failed to fetch recursive dependencies of package '%s': %s" % (pkg_name, e))
    finally:
        sys.stderr = stderr
    dependencies -= set(package_names)
    return dependencies


def get_recursive_dependencies_on(distro, package_names, excludes=None, limit=None, source=False):
    excludes = set(excludes or [])
    limit = set(limit or [])
    dependencies = set([])
    if source and distro.source_packages:
        walker = UpstreamDevelopmentDependencyWalker(distro)
    else:
        walker = DependencyWalker(distro)

    # to improve performance limit search space if possible
    if limit:
        released_names, _ = get_package_names(distro)
        excludes.update(set(released_names) - limit - set(package_names))

    # redirect all stderr output to logger
    stderr = sys.stderr
    sys.stderr = CustomLogger()
    try:
        for pkg_name in package_names:
            dependencies |= walker.get_recursive_depends_on(
                pkg_name,
                DEPEND_TYPES,
                ignore_pkgs=dependencies | excludes)
    finally:
        sys.stderr = stderr
    dependencies -= set(package_names)
    return dependencies


def generate_rosinstall(distro, package_names, flat=False, tar=False):
    rosinstall_data = []
    for pkg_name in package_names:
        rosinstall_data.extend(_generate_rosinstall_for_package(distro, pkg_name, flat=flat, tar=tar))
    return rosinstall_data


def _generate_rosinstall_for_package(distro, pkg_name, flat=False, tar=False):
    pkg = distro.release_packages[pkg_name]
    repo = distro.repositories[pkg.repository_name].release_repository
    assert repo is not None and repo.version is not None, 'Package "%s" does not have a version"' % pkg_name

    local_name = pkg_name
    if not flat and repo.package_names != [pkg_name]:
        local_name = '%s/%s' % (repo.name, local_name)
    release_tag = get_release_tag(repo, pkg_name)
    return _generate_rosinstall(local_name, repo.url, release_tag, tar=tar, vcs_type=repo.type)


def _generate_rosinstall(local_name, url, release_tag, tar=False, vcs_type=None):
    logger = logging.getLogger('rosinstall_generator.generate')

    if tar:
        # Github tarball:    https://github.com/ros/ros_comm/archive/1.11.20.tar.gz
        # Bitbucket tarball: https://bitbucket.org/osrf/gazebo/get/gazebo7_7.3.1.tar.gz
        # Gitlab tarball:    https://gitlab.com/gitlab-org/gitlab-ce/-/archive/master/archive.tar.gz
        match = re.match(r'(?:\w+:\/\/|git@)([\w.-]+)[:/]([\w./-]*?)(?:\.git)?$', url)

        if match:
            server, repo_path = match.groups()
            url_templates = {
                'github': 'https://{0}/{1}/archive/{2}.tar.gz',
                'bitbucket': 'https://{0}/{1}/get/{2}.tar.gz',
                'gitlab': 'https://{0}/{1}/-/archive/{2}/archive.tar.gz'
            }
            for server_key, tarball_url_template in url_templates.items():
                if server_key in server:
                    return [{ 'tar': {
                        'local-name': local_name,
                        'uri': tarball_url_template.format(server, repo_path, release_tag),
                        'version': '{0}-{1}'.format(os.path.basename(repo_path), release_tag.replace('/', '-'))
                    }}]
            logger.log(logging.WARN, "Tarball requested for repo '{0}', but git server '{1}' is unrecognized.".format(
                local_name, server))
        else:
            logger.log(logging.WARN, "Tarball requested for repo '{0}', but I can't parse git URL '{1}'.".format(
                local_name, url))

        logger.log(logging.WARN, "Falling back on git clone for repo '{0}'.".format(local_name))

    return [{ vcs_type or 'git': {
        'local-name': local_name,
        'uri': url,
        'version': release_tag
    }}]
