import React from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App.jsx';
import { createScoreSession } from './score/score-session.js';
import '@fontsource/barlow/latin-400.css';
import '@fontsource/barlow/latin-500.css';
import '@fontsource/barlow/latin-600.css';
import '@fontsource/barlow/latin-700.css';
import '@fontsource/barlow-condensed/latin-600.css';
import '@fontsource/barlow-condensed/latin-700.css';
import '@fontsource/dm-mono/latin-400.css';
import '@fontsource/dm-mono/latin-500.css';
import './styles.css';
import { applyTextSize, applyTheme, loadTextSize, loadTheme } from './settings.js';
import { applyLanguage, loadLanguage } from './i18n.js';

// The language, text size and theme chosen on this device apply from the first paint.
applyLanguage(loadLanguage());
applyTextSize(loadTextSize());
applyTheme(loadTheme());

createRoot(document.getElementById('root')).render(<App session={createScoreSession()} />);
