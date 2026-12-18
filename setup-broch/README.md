# setup-broch

A GitHub Action that installs the Broch CLI and points it at your Broch server, so a GitHub
Actions job can use Developer Access and Share as a **workload**: it signs in with the job's own
GitHub OIDC token, with no stored Broch credential or provider secret.

```yaml
jobs:
  deploy:
    runs-on: ubuntu-latest
    permissions:
      id-token: write
    steps:
      - uses: broch-io/broch-deploy/setup-broch@vX.Y.Z   # X.Y.Z: your Broch server's version
        with:
          server-url: https://broch.example.com
```

For Developer Access, start from the workflow your Broch server generates for a GitHub
workload's Access policy (your Broch administrator can copy it from the policy): it names this
Action at your server's version with your server's values, and waits until every service it
connects to is reachable before a later step uses it.

`broch access` and `broch share` keep running for the rest of the job, so start them in the
background.

The job is signed in only if your Broch administrator has trusted GitHub's issuer and given this
repository's workload (its branch or environment) a grant. The CLI asks the runner for a fresh
token before each sign-in; the token names the server URL as its audience unless you set
`audience`.

## Inputs

| Input | Required | What it does |
| --- | --- | --- |
| `server-url` | yes | Your Broch server's URL. Later steps get it as `BROCH_SERVER_URL`. |
| `audience` | no | The audience the GitHub token must name, when your trusted issuer expects one other than the server URL. Later steps get it as `BROCH_WORKLOAD_AUDIENCE`. Once it is set in a job, a later run of this Action in that job must give it too. Give it here rather than in the workflow's `env`. |

## What it does

1. Fails with a clear message when the job has no `id-token: write` permission (GitHub never
   gives the token to a pull request from a fork), when `server-url` is empty or either input is
   more than one line, when `audience` is left out while `BROCH_WORKLOAD_AUDIENCE` is already set
   in the job, or on a runner that is not Linux.
2. Uses the runner's Node.js when it is 22.19 or later, and otherwise sets up Node.js 22, which
   later steps of the job then use too.
3. Downloads the Broch CLI from the npm registry, checks it against the integrity this Action
   pins, and puts `broch` on the `PATH`. It runs no `npm install`.
4. Sets `BROCH_SERVER_URL`, and `BROCH_WORKLOAD_AUDIENCE` when `audience` is given, for the rest
   of the job.

## Versions

The Action's version is the Broch version: `setup-broch@vX.Y.Z` installs the Broch CLI `X.Y.Z`.
Use the version of your Broch server.
