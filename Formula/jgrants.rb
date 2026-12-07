# Generated from verified release archives by scripts/release_bundle.py.
class Jgrants < Formula
  desc "JGrants public API CLI for agents"
  homepage "https://github.com/dj-thank/jgrants-cli"
  version "0.4.2"
  license "MIT"

  on_macos do
    depends_on arch: :arm64
    url "https://github.com/dj-thank/jgrants-cli/releases/download/v0.4.2/jgrants-v0.4.2-aarch64-apple-darwin.tar.gz"
    sha256 "bc8511d063ceabbeb1b8de2f792666889a2f24f16d574a0edfff9d4d389c4b31"
  end

  on_linux do
    depends_on arch: :x86_64
    url "https://github.com/dj-thank/jgrants-cli/releases/download/v0.4.2/jgrants-v0.4.2-x86_64-unknown-linux-gnu.tar.gz"
    sha256 "b31313f8e348b0a368f291c6f317a912eeede73af804f37503920c925adffe7e"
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
