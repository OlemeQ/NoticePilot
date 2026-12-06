BEGIN;

ALTER TABLE noticepilot.published_notice_calendar_entry
  DROP CONSTRAINT published_notice_calendar_entry_board,
  ADD CONSTRAINT published_notice_calendar_entry_board
    CHECK (board_id IN (
      '504', '715', '717', '719', '720', '721', 'biz-community-notice'
    ));

ALTER TABLE noticepilot.published_notice_collection_checkpoint
  DROP CONSTRAINT published_notice_collection_checkpoint_board,
  ADD CONSTRAINT published_notice_collection_checkpoint_board
    CHECK (board_id IN (
      '504', '715', '717', '719', '720', '721', 'biz-community-notice'
    ));

ALTER TABLE noticepilot.published_notice_calendar_entry
  DROP CONSTRAINT published_notice_calendar_entry_source_url,
  ADD CONSTRAINT published_notice_calendar_entry_source_url
    CHECK (
      (
        board_id = 'biz-community-notice'
        AND source_url =
          'https://biz.kangwon.ac.kr/biz/community/notice.do?mode=view&articleNo='
          || notice_id
          || '&article.offset=0&articleLimit=10'
      )
      OR
      (
        board_id <> 'biz-community-notice'
        AND source_url IN (
          'https://kangwon.ac.kr/ko/bbs/' || board_id || '/detail.do?pstSn=' || notice_id,
          'https://www.kangwon.ac.kr/ko/bbs/' || board_id || '/detail.do?pstSn=' || notice_id
        )
      )
    );

COMMIT;
