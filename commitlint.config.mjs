// The rules for commit messages, which CI checks on every pull request with commitlint.
//
// A message is a conventional commit: a type, a colon, and what the commit does, as in
// "fix: keep the wait when you begin a review". The body says why, at whatever length
// that takes.

export default {
  extends: ['@commitlint/config-conventional'],

  rules: {
    'type-enum': [2, 'always', [
      'revert', 'feat', 'fix', 'perf', 'docs', 'test', 'build', 'refactor', 'style', 'chore', 'temp',
    ]],
    // Room for a pull request number that a squash merge adds.
    'header-max-length': [2, 'always', 110],

    // Bodies and footers are prose, wrapped as their writer likes.
    'body-leading-blank': [0],
    'body-max-line-length': [0],
    'footer-leading-blank': [0],
    'footer-max-line-length': [0],
    'subject-case': [0],
    'subject-full-stop': [0],
  },

  // GitHub's own revert messages, as in: Revert "add the thing" (#12)
  ignores: [(message) => /^Revert ".*"( \(#\d+\))?/.test(message)],
};
