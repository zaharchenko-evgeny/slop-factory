"""pi headless (skills/factory-setup/references/harnesses.md)."""
import shutil

from ports.agent import probe_cli


class Runner:
    name, cli, skill_dir = "pi", "pi", ".agents/skills"
    env = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY")  # what an isolated executor passes in (ADR-0029)
    # models.json names the providers, so a sandbox needs it: auth.json alone leaves pi without the provider
    auth_files = ("~/.pi/agent/auth.json", "~/.pi/agent/models.json")
    api_hosts = ("api.anthropic.com", "api.openai.com", "host.docker.internal", "localhost")  # a provider on the host's loopback is named `localhost` by its policy

    def command(self, prompt, model, write, isolated=False):
        """pi takes the full `provider/model`."""
        return ["pi", "-p", "--model", model, prompt]

    def probe(self, which=shutil.which):
        return probe_cli(self, which)
