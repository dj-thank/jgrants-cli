# Generated from verified release archives by scripts/release_bundle.py.
class Jgrants < Formula
  desc "JGrants public API CLI for agents"
  homepage "https://github.com/dj-thank/jgrants-cli"
  version "0.4.1"
  license "MIT"

  on_macos do
    depends_on arch: :arm64
    url "https://github.com/dj-thank/jgrants-cli/releases/download/v0.4.1/jgrants-v0.4.1-aarch64-apple-darwin.tar.gz"
    sha256 "87810a98e4571796c1547e1468c0a2dc9a7c0d97c4438a1f850dee55b0a92926"
  end

  on_linux do
    depends_on arch: :x86_64
    url "https://github.com/dj-thank/jgrants-cli/releases/download/v0.4.1/jgrants-v0.4.1-x86_64-unknown-linux-gnu.tar.gz"
    sha256 "3e6fee20015309e04ff1b06ea4a051b9593b269bd7eccd57a8fac727c2d66c8c"
  end

  def install
    bin.install "jgrants"
    doc.install "INSTALL.txt", "BUILD.json", "SHA256SUMS"
    pkgshare.install "skills", "scripts"
  end

  def caveats
    <<~EOS
      PDF/Office conversion is optional: run `jgrants doctor` for setup guidance.
      Linux binaries require glibc 2.35 or later.
      Matching Agent Skill: #{pkgshare}/skills/jgrants
      Project installer: python3 #{pkgshare}/scripts/install_skill.py --agent codex --scope project --project-dir /path/to/project
    EOS
  end

  test do
    assert_match "jgrants #{version} (Rust)", shell_output("#{bin}/jgrants --version")
    assert_path_exists pkgshare/"skills/jgrants/references/evidence-record.md"
    (testpath/"sample.txt").write("JGrants 日本語 read test\n")
    output = shell_output("#{bin}/jgrants read #{testpath}/sample.txt --text")
    assert_match "JGrants 日本語 read test", output
  end
end
