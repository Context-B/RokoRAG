// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

module.exports = {
  content: {
    relative: true,
    files: ['./templates/**/*.html', './static/**/*.js', '!./static/vendor/**', './**/*.py'],
  },
};
