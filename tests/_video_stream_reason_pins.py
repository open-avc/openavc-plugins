"""The Video Stream tile's pins for the reason it shows when there is no
picture, part of tests/test_video_stream_pins.py's EXPECTED (its docstring
says how a pin is read). Their scenarios come last in
tests/fixtures/video_stream_pins.cjs, so these come last too.
"""

REASON_PINS = {
    # The server's reason for the failed pull, from the next delivery answer, stays on the tile through every retry; a picture clears it.
    'mjpeg_keeps_the_servers_reason_while_it_retries': [
        "fetch GET ext/delivery/cam headers={}",
        "view overlay \"Connecting…\" +spinner | label hidden(\"CAM\") | video hidden | img shown src=ext/mjpeg/cam",
        "fetch POST ext/report headers={\"Content-Type\":\"application/json\"} body=\"{\\\"stream_id\\\":\\\"cam\\\",\\\"reason\\\":\\\"no frame from source\\\"}\"",
        "timer set #1 750",
        "view overlay \"Reconnecting… (no frame from source)\" +spinner +retry | label hidden(\"CAM\") | video hidden | img hidden",
        "timer fire #1",
        "fetch GET ext/delivery/cam headers={}",
        "view overlay \"Reconnecting… (no answer from 169.254.10.1:8080, tried from 192.168.1.78)\" +spinner | label hidden(\"CAM\") | video hidden | img shown src=ext/mjpeg/cam",
        "fetch POST ext/report headers={\"Content-Type\":\"application/json\"} body=\"{\\\"stream_id\\\":\\\"cam\\\",\\\"reason\\\":\\\"no answer from 169.254.10.1:8080, tried from 192.168.1.78\\\"}\"",
        "timer set #2 1500",
        "view overlay \"Reconnecting… (no answer from 169.254.10.1:8080, tried from 192.168.1.78)\" +spinner +retry | label hidden(\"CAM\") | video hidden | img hidden",
        "timer fire #2",
        "fetch GET ext/delivery/cam headers={}",
        "view overlay \"Reconnecting… (no answer from 169.254.10.1:8080, tried from 192.168.1.78)\" +spinner | label hidden(\"CAM\") | video hidden | img shown src=ext/mjpeg/cam",
        "view overlay hidden | label hidden(\"CAM\") | video hidden | img shown src=ext/mjpeg/cam",
        "fetch POST ext/report headers={\"Content-Type\":\"application/json\"} body=\"{\\\"stream_id\\\":\\\"cam\\\",\\\"reason\\\":\\\"no frame from source\\\"}\"",
        "timer set #3 750",
        "view overlay \"Reconnecting… (no frame from source)\" +spinner +retry | label hidden(\"CAM\") | video hidden | img hidden",
    ],
    # A reason the server holds from before this tile failed is not shown while it connects: the picture may be about to arrive.
    'mjpeg_a_reason_before_this_tile_failed_is_not_shown': [
        "fetch GET ext/delivery/cam headers={}",
        "view overlay \"Connecting…\" +spinner | label hidden(\"CAM\") | video hidden | img shown src=ext/mjpeg/cam",
        "view overlay hidden | label hidden(\"CAM\") | video hidden | img shown src=ext/mjpeg/cam",
    ],
    # The reason is the source's: switching the tile to another source leaves it behind.
    'mjpeg_a_reason_stays_with_its_source': [
        "fetch GET ext/delivery/cam headers={}",
        "view overlay \"Connecting…\" +spinner | label hidden(\"CAM\") | video hidden | img shown src=ext/mjpeg/cam",
        "fetch POST ext/report headers={\"Content-Type\":\"application/json\"} body=\"{\\\"stream_id\\\":\\\"cam\\\",\\\"reason\\\":\\\"connection refused by 10.0.0.9:80\\\"}\"",
        "timer set #1 750",
        "view overlay \"Reconnecting… (connection refused by 10.0.0.9:80)\" +spinner +retry | label hidden(\"CAM\") | video hidden | img hidden",
        "timer clear #1",
        "fetch GET ext/delivery/door headers={}",
        "view overlay \"Connecting…\" +spinner | label hidden(\"DOOR\") | video hidden | img shown src=ext/mjpeg/door",
    ],
}
