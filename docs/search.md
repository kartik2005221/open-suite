---
layout: default
title: Search the documentation
description: Search every page of the Open Suite documentation, locally in your browser.
search-exclude: true
---

<section class="pad">
  <div class="wrap docs-content">
    <h1>Search the documentation</h1>
    <p>Search runs entirely in your browser over a static index built with the site. Nothing you type is sent to a server.</p>
    <form id="search-form" class="search-form" role="search">
      <label class="sr-only" for="search-input">Search the documentation</label>
      <input id="search-input" type="search" placeholder="Search for a tool, a platform or a setting" autocomplete="off" spellcheck="false">
      <button class="btn btn-primary" type="submit">Search</button>
    </form>
    <p id="search-status" role="status">Type a word or phrase to search the documentation.</p>
    <ul id="search-results" class="results" aria-label="Search results"></ul>
    <p class="hero-note">Tip: press <kbd>/</kbd> anywhere on this page to focus the search box, and use the arrow keys to move through results.</p>
  </div>
</section>
