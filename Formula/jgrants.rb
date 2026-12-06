# Generated from verified release archives by scripts/release_bundle.py.
class Jgrants < Formula
  desc "JGrants public API CLI for agents"
  homepage "https://github.com/dj-thank/jgrants-cli"
  version "0.4.0"
  license "MIT"

  on_macos do
    depends_on arch: :arm64
    url "https://github.com/dj-thank/jgrants-cli/releases/download/v0.4.0/jgrants-v0.4.0-aarch64-apple-darwin.tar.gz"
    sha256 "f793fa510df0c8b16caee541117fcdec569c4b30826f464a8717b5a56cf51fd0"
  end

  on_linux do
    depends_on arch: :x86_64
    url "https://github.com/dj-thank/jgrants-cli/releases/download/v0.4.0/jgrants-v0.4.0-x86_64-unknown-linux-gnu.tar.gz"
    sha256 "711bb4278733199eab58bec59d2a221e7d169275a9a67e3ca840197bbac36b66"
  end

  def install
    bin.install "jgrants"
    doc.install "INSTALL.txt", "BUILD.json", "SHA256SUMS"
  end

  def caveats
    <<~EOS
      PDF/Office conversion is optional: run `jgrants doctor` for setup guidance.
      Linux binaries require glibc 2.35 or later.
      Agent Skill setup: https://github.com/dj-thank/jgrants-cli#readme
    EOS
  end

  test do
    assert_match "jgrants #{version} (Rust)", shell_output("#{bin}/jgrants --version")
    (testpath/"sample.txt").write("JGrants 日本語 read test\n")
    output = shell_output("#{bin}/jgrants read #{testpath}/sample.txt --text")
    assert_match "JGrants 日本語 read test", output
  end
end
